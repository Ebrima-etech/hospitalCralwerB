"""Each test checks one promise made in plan v1.1. All people are made up."""
import time
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.db import OperationalError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from . import totp
from .models import (AccessGrant, AccessLog, Card, Centre, ConditionMapping, Consent, MatchReview, MedicalEntry,
                     Patient, ScanLog, SourceRecord, SyncEvent, User)

PASSWORD = 'test-only-5831'
CONSENT = dict(given_by='Test Person', wording_version='1', given_at='2026-01-10T09:00:00Z')
PERSON = dict(full_name='Awa Testa', date_of_birth='1980-04-02', national_id='ID1', phone='000 1234567',
              address='1 Example Street', blood_type={'value': 'O+', 'lab_confirmed': True},
              allergies=[{'name': 'Penicillin'}], conditions=[{'name': 'HBP'}], medications=[{'name': 'Amlodipine'}],
              emergency_contacts=[{'name': 'Ebou Testa', 'relationship': 'Brother', 'phone': '000 7654321'}])


@override_settings(INTERNAL_KEY='test-key', REQUIRE_2FA=False, SECURE_SSL_REDIRECT=False,
                   PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])  # only to keep tests fast
class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.keys, self.n = {}, 0
        self.a, self.b = self.centre('A'), self.centre('B')
        self.medic, self.medic_b = self.user('medic', 'medical', self.a), self.user('medicb', 'medical', self.b)
        self.volunteer = self.user('vol', 'volunteer', self.a)
        self.admin, self.system = self.user('admin', 'centre_admin', self.a), self.user('sys', 'system_admin', None)

    def centre(self, name):
        centre = Centre(name=name, region=f'Region {name}')
        self.keys[name] = centre.new_api_key()
        centre.save()
        return centre

    def user(self, name, role, centre):
        return User.objects.create_user(name, PASSWORD, full_name=name, role=role, centre=centre,
                                        must_change_password=False)

    def as_(self, user):
        client = APIClient()
        client.force_login(user)
        return client

    def sync(self, centre, local_id='P1', version=1, action='upsert', person=None, **extra):
        self.n += 1
        event = dict(event_id=f'e{self.n}', action=action, local_id=local_id, version=version, **extra)
        if action == 'upsert':
            event = {'consent': CONSENT, 'patient': {**PERSON, **(person or {})}, **event}
        return self.push(centre, event)

    def push(self, centre, event):
        response = APIClient().post('/api/v1/sync/events/', {'events': [event]}, format='json',
                                    HTTP_AUTHORIZATION=f'Api-Key {self.keys[centre.name]}')
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['results'][0]

    def record(self, centre, local_id='P1'):
        return SourceRecord.objects.get(centre=centre, local_id=local_id)

    def issue(self, user, record, **choices):
        response = self.as_(user).post(f'/api/v1/records/{record.pk}/cards/',
                                       {'choices': choices, 'consent': CONSENT}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return response.data, response.data['url'].rsplit('/', 1)[1]

    def scan(self, token, key='test-key', address='10.1.2.3'):
        return APIClient().post('/api/v1/scan/', {'token': token, 'address': address, 'device': 'Android'},
                                format='json', HTTP_X_INTERNAL_KEY=key)

    def register(self, **person):
        data = {**PERSON, 'national_id': '', 'full_name': 'Kumba Caravano', 'phone': '000 9999999',
                'date_of_birth': '1990-01-01', 'consent': CONSENT, **person}
        return self.as_(self.volunteer).post('/api/v1/volunteer/people/', data, format='json')


class PublicScan(Base):
    def test_shows_only_emergency_information(self):
        self.sync(self.a)
        _, token = self.issue(self.medic, self.record(self.a))
        response = self.scan(token)
        self.assertEqual(set(response.data), {
            'first_name', 'photo', 'allergies', 'blood_type', 'conditions', 'medications', 'emergency_contact',
            'verified', 'updated_at'})
        self.assertEqual(response.data['first_name'], 'Awa')
        self.assertEqual(response.data['blood_type'], 'O+')
        self.assertIsNone(response.data['conditions'])
        self.assertIsNone(response.data['medications'])
        for private in ('Awa Testa', '1980', 'Example Street', 'ID1', '1234567', 'HBP', 'Amlodipine'):
            self.assertNotIn(private, response.content.decode())
        self.assertIn('no-store', response['Cache-Control'])

    def test_patient_choices_are_followed_and_can_change(self):
        self.sync(self.a)
        card, token = self.issue(self.medic, self.record(self.a), conditions=True, allergies=False)
        data = self.scan(token).data
        self.assertEqual(data['conditions'], [{'name': 'HBP', 'verified': True}])
        self.assertIsNone(data['allergies'])
        self.as_(self.medic).patch(f'/api/v1/cards/{card["id"]}/', {'choices': {'allergies': True}, 'consent': CONSENT},
                                   format='json')
        data = self.scan(token).data
        self.assertIsNone(data['conditions'])
        self.assertEqual(data['allergies'][0]['name'], 'Penicillin')
        self.assertEqual(Consent.objects.filter(kind='card').count(), 2)

    def test_revoked_and_replaced_cards_stop_at_once(self):
        self.sync(self.a)
        _, first = self.issue(self.medic, self.record(self.a))
        card, second = self.issue(self.medic, self.record(self.a))
        self.assertEqual(self.scan(first).status_code, 404)
        self.assertEqual(self.scan(second).status_code, 200)
        self.as_(self.medic).delete(f'/api/v1/cards/{card["id"]}/')
        revoked, unknown = self.scan(second), self.scan('nonsense')
        self.assertEqual((revoked.status_code, revoked.data), (unknown.status_code, unknown.data))
        self.assertEqual(list(ScanLog.objects.order_by('id').values_list('result', flat=True)),
                         ['revoked', 'shown', 'revoked', 'unknown'])
        self.assertEqual(ScanLog.objects.first().network, '10.1.2.0/24')

    def test_token_is_never_stored(self):
        self.sync(self.a)
        _, token = self.issue(self.medic, self.record(self.a))
        self.assertGreaterEqual(len(token), 40)
        self.assertNotEqual(Card.objects.get().token_hash, token)

    def test_only_the_web_server_may_ask(self):
        self.assertEqual(self.scan('x', key='wrong').status_code, 403)
        with override_settings(INTERNAL_KEY=''):
            self.assertEqual(self.scan('x', key='').status_code, 403)

    def test_guessing_is_stopped_without_blocking_other_networks(self):
        self.sync(self.a)
        _, token = self.issue(self.medic, self.record(self.a))
        codes = [self.scan(f'guess{i}').status_code for i in range(31)]
        self.assertEqual((codes[29], codes[30]), (404, 429))
        self.assertEqual(self.scan(token, address='10.9.9.9').status_code, 200)

    def test_blood_type_needs_one_agreed_lab_result(self):
        self.sync(self.a, person={'blood_type': {'value': 'O+', 'lab_confirmed': False}})
        _, token = self.issue(self.medic, self.record(self.a))
        self.assertEqual(self.scan(token).data['blood_type'], 'Not confirmed')
        self.sync(self.a, version=2)
        self.assertEqual(self.scan(token).data['blood_type'], 'O+')
        self.sync(self.b, person={'blood_type': {'value': 'A+', 'lab_confirmed': True}})  # links by national ID
        self.assertEqual(self.scan(token).data['blood_type'], 'Not confirmed')

    def test_allergies_from_every_centre_are_shown(self):
        self.sync(self.a)
        self.sync(self.b, person={'allergies': [{'name': 'penicillin'}, {'name': 'Aspirin'}]})
        _, token = self.issue(self.medic, self.record(self.a))
        self.assertEqual([x['name'].lower() for x in self.scan(token).data['allergies']], ['aspirin', 'penicillin'])


class Sync(Base):
    def test_needs_consent_and_a_valid_key(self):
        result = self.push(self.a, dict(event_id='x', action='upsert', local_id='P1', version=1, patient=PERSON))
        self.assertEqual(result['result'], 'error')
        self.assertFalse(Patient.objects.exists())
        self.assertIn(APIClient().post('/api/v1/sync/events/', {'events': []}, format='json',
                                       HTTP_AUTHORIZATION='Api-Key wrong').status_code, (401, 403))

    def test_repeats_and_old_versions_change_nothing(self):
        event = dict(event_id='same', action='upsert', local_id='P1', version=5, patient=PERSON, consent=CONSENT)
        self.assertEqual(self.push(self.a, event)['result'], 'applied')
        self.assertEqual(self.push(self.a, event)['result'], 'duplicate')
        self.assertEqual(self.sync(self.a, version=4, person={'full_name': 'Old Name'})['result'], 'stale')
        self.assertEqual(self.record(self.a).full_name, 'Awa Testa')

    def test_one_bad_event_does_not_block_the_rest_or_leak_into_logs(self):
        bad = dict(event_id='bad', action='upsert', local_id='P1', version=1, consent=CONSENT,
                   patient={**PERSON, 'blood_type': {'value': 'SECRETVALUE'}})
        good = dict(event_id='good', action='upsert', local_id='P2', version=1, consent=CONSENT, patient=PERSON)
        response = APIClient().post('/api/v1/sync/events/', {'events': [bad, 'junk', good]}, format='json',
                                    HTTP_AUTHORIZATION=f'Api-Key {self.keys["A"]}')
        self.assertEqual([r['result'] for r in response.data['results']], ['error', 'error', 'applied'])
        self.assertNotIn('SECRETVALUE', ' '.join(SyncEvent.objects.values_list('error', flat=True)))
        bad['patient'] = PERSON  # a corrected event may reuse its id
        self.assertEqual(self.push(self.a, bad)['result'], 'applied')

    def test_withdrawal_erases_and_cannot_be_undone_by_a_late_event(self):
        self.sync(self.a)
        _, token = self.issue(self.medic, self.record(self.a))
        self.sync(self.a, action='withdraw', version=3)
        self.assertEqual(self.scan(token).status_code, 404)
        self.assertFalse(Patient.objects.exists() or MedicalEntry.objects.exists() or Consent.objects.exists())
        self.assertEqual(self.sync(self.a, version=2)['result'], 'stale')
        self.assertEqual(self.sync(self.a, version=4)['result'], 'error')  # still the old consent
        fresh = {**CONSENT, 'given_at': (timezone.now() + timedelta(minutes=1)).isoformat()}
        self.assertEqual(self.sync(self.a, version=5, consent=fresh)['result'], 'applied')

    def test_merge_keeps_the_card_working(self):
        self.sync(self.a, 'P1')
        self.sync(self.a, 'P2', person={'national_id': '', 'full_name': 'Somebody Else', 'date_of_birth': '1970-01-01',
                                        'phone': ''})
        _, token = self.issue(self.medic, self.record(self.a, 'P2'))
        self.sync(self.a, 'P2', version=2, action='merge', into='P1')
        self.assertEqual(self.scan(token).data['first_name'], 'Awa')
        self.assertEqual(SourceRecord.objects.count(), 1)

    def test_sharing_switch_removes_existing_and_future_data(self):
        self.sync(self.a)
        self.as_(self.admin).patch('/api/v1/centre/', {'sharing': {'conditions': False, 'address': False}}, format='json')
        self.assertFalse(MedicalEntry.objects.filter(kind='condition').exists())
        self.sync(self.a, version=2)
        self.assertFalse(MedicalEntry.objects.filter(kind='condition').exists())
        self.assertEqual(self.record(self.a).address, '')
        self.assertTrue(MedicalEntry.objects.filter(kind='allergy').exists())

    def test_condition_mapping_keeps_the_original_words(self):
        self.sync(self.a)
        entry = MedicalEntry.objects.get(kind='condition')
        self.assertEqual((entry.value, entry.icd10), ('HBP', ''))
        data = self.as_(self.admin).get('/api/v1/centre/').data
        self.assertEqual(data['unmapped'], ['hbp'])
        self.as_(self.admin).post('/api/v1/centre/mappings/', {'local_name': 'HBP', 'icd10': 'I10'}, format='json')
        entry.refresh_from_db()
        self.assertEqual((entry.value, entry.icd10), ('HBP', 'I10'))
        self.assertTrue(ConditionMapping.objects.filter(local_name='hbp').exists())


class Matching(Base):
    def test_strong_match_links_automatically(self):
        self.sync(self.a)
        self.sync(self.b)
        self.assertEqual(Patient.objects.count(), 1)

    def test_weak_matches_wait_for_a_person(self):
        self.sync(self.a)
        self.sync(self.b, person={'national_id': ''})
        self.assertEqual(Patient.objects.count(), 2)
        self.assertEqual(MatchReview.objects.get().status, 'pending')

    def test_same_id_with_different_details_is_not_linked(self):
        self.sync(self.a)
        self.sync(self.b, person={'full_name': 'Modou Other', 'phone': ''})
        self.assertEqual(Patient.objects.count(), 2)
        self.assertIn('differs', MatchReview.objects.get().reason)

    def test_name_alone_is_ignored(self):
        self.sync(self.a, person={'national_id': ''})
        self.sync(self.b, person={'national_id': '', 'date_of_birth': '1999-09-09', 'phone': ''})
        self.assertFalse(MatchReview.objects.exists())

    def test_card_links_but_a_borrowed_card_does_not(self):
        self.sync(self.a)
        _, token = self.issue(self.medic, self.record(self.a))
        self.sync(self.b, 'P1', person={'national_id': '', 'card_token': token})
        self.assertEqual(Patient.objects.count(), 1)
        self.sync(self.b, 'P2', person={'national_id': '', 'card_token': token, 'full_name': 'Modou Other',
                                        'date_of_birth': '2001-01-01', 'phone': ''})
        self.assertEqual(Patient.objects.count(), 2)

    def test_a_link_can_be_undone_and_stays_undone(self):
        self.sync(self.a)
        _, token = self.issue(self.medic, self.record(self.a))
        self.sync(self.b, person={'allergies': [{'name': 'Aspirin'}]})
        record = self.record(self.b)
        response = self.as_(self.medic_b).post(f'/api/v1/records/{record.pk}/split/', {'note': 'Different people'},
                                               format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([x['name'] for x in self.scan(token).data['allergies']], ['Penicillin'])
        self.sync(self.b, version=2, person={'address': 'New'})
        self.sync(self.b, version=3, person={'phone': '000 5555555'})
        self.assertEqual(Patient.objects.count(), 2)

    def test_review_decisions(self):
        self.sync(self.a)
        self.sync(self.b, person={'national_id': ''})
        review, client = MatchReview.objects.get(), self.as_(self.medic)
        self.assertEqual(client.post(f'/api/v1/reviews/{review.pk}/', {'decision': 'linked'}, format='json').status_code, 400)
        client.post(f'/api/v1/reviews/{review.pk}/', {'decision': 'linked', 'note': 'Asked the patient'}, format='json')
        self.assertEqual(Patient.objects.count(), 1)
        review.refresh_from_db()
        self.assertEqual((review.status, review.decided_by), ('linked', self.medic))

    def test_changed_details_reopen_a_link(self):
        self.sync(self.a)
        self.sync(self.b)
        self.sync(self.b, version=2, person={'full_name': 'Modou Other', 'date_of_birth': '2001-01-01'})
        review = MatchReview.objects.get()
        self.as_(self.medic).post(f'/api/v1/reviews/{review.pk}/', {'decision': 'separate', 'note': 'ID typed wrong'},
                                  format='json')
        self.assertEqual(Patient.objects.count(), 2)


class Access(Base):
    def test_staff_need_a_card_or_reason_for_other_centres(self):
        self.sync(self.b)
        patient, client = self.record(self.b).patient_id, self.as_(self.medic)
        url = f'/api/v1/patients/{patient}/'
        self.assertEqual(client.get(url).status_code, 403)
        self.assertEqual(client.get('/api/v1/patients/?q=Awa').data, [])
        find = dict(full_name='Testa Awa', date_of_birth='1980-04-02')
        self.assertEqual(client.post('/api/v1/patients/find/', find, format='json').status_code, 400)
        client.post('/api/v1/patients/find/', {**find, 'reason': 'Unconscious in our ward'}, format='json')
        self.assertEqual(client.get(url).status_code, 200)
        self.assertTrue(AccessLog.objects.filter(user=self.medic, patient_id=patient, reason='Unconscious in our ward').exists())
        AccessGrant.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(client.get(url).status_code, 403)

    def test_card_scan_opens_the_record_for_staff(self):
        self.sync(self.b)
        _, token = self.issue(self.medic_b, self.record(self.b))
        client = self.as_(self.medic)
        found = client.post('/api/v1/patients/by-card/', {'code': f'http://x/c/{token}'}, format='json')
        self.assertEqual(client.get(f'/api/v1/patients/{found.data["id"]}/').status_code, 200)

    def test_every_view_is_logged(self):
        self.sync(self.a)
        patient = self.record(self.a).patient_id
        for _ in range(2):
            self.as_(self.medic).get(f'/api/v1/patients/{patient}/')
        self.assertEqual(AccessLog.objects.filter(patient_id=patient, action='viewed record').count(), 2)

    def test_each_role_reaches_only_its_own_endpoints(self):
        self.sync(self.a)
        patient = f'/api/v1/patients/{self.record(self.a).patient_id}/'
        allowed = {
            patient: [self.medic], '/api/v1/patients/': [self.medic, self.medic_b], '/api/v1/queue/': [self.medic, self.medic_b],
            '/api/v1/volunteer/people/': [self.volunteer], '/api/v1/centre/': [self.admin],
            '/api/v1/users/': [self.admin, self.system], '/api/v1/centres/': [self.system],
            '/api/v1/stats/': [self.system], '/api/v1/logs/': [self.system]}
        for url, users in allowed.items():
            self.assertEqual(APIClient().get(url).status_code, 403, url)
            for user in (self.medic, self.medic_b, self.volunteer, self.admin, self.system):
                self.assertEqual(self.as_(user).get(url).status_code, 200 if user in users else 403, (url, user.username))

    def test_staff_cannot_change_hospital_data_but_can_flag_it(self):
        self.sync(self.a)
        client, record = self.as_(self.medic), self.record(self.a)
        entry = record.entries.first()
        self.assertEqual(client.patch(f'/api/v1/entries/{entry.pk}/', {'name': 'X'}, format='json').status_code, 400)
        client.post(f'/api/v1/records/{record.pk}/flag/', {'message': 'Wrong allergy'}, format='json')
        self.assertEqual(len(client.get('/api/v1/queue/').data['flags']), 1)
        self.sync(self.a, version=2)
        self.assertEqual(len(client.get('/api/v1/queue/').data['flags']), 0)


class Volunteers(Base):
    def test_consent_comes_first(self):
        self.assertEqual(self.register(consent=None).status_code, 400)
        self.assertFalse(Patient.objects.exists())

    def test_entries_are_unverified_and_blood_type_is_only_reported(self):
        response = self.register()
        record = SourceRecord.objects.get()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertFalse(record.entries.exclude(status='unverified').exists() or record.entries.filter(lab_confirmed=True).exists())
        _, token = self.issue(self.volunteer, record)
        data = self.scan(token).data
        self.assertEqual((data['verified'], data['blood_type'], data['allergies'][0]['verified']), (False, 'Not confirmed', False))

    def test_only_the_assigned_centres_medical_staff_verify(self):
        self.register()
        record = SourceRecord.objects.get()
        for user in (self.medic_b, self.admin, self.volunteer, self.system):
            self.assertEqual(self.as_(user).post(f'/api/v1/records/{record.pk}/verify/').status_code, 403)
        blood = record.entries.get(kind='blood_type')
        self.as_(self.medic).patch(f'/api/v1/entries/{blood.pk}/', {'lab_confirmed': True}, format='json')
        self.assertEqual(self.as_(self.medic).post(f'/api/v1/records/{record.pk}/verify/').status_code, 200)
        put = self.as_(self.volunteer).put(f'/api/v1/volunteer/people/{record.pk}/', PERSON, format='json')
        self.assertEqual(put.status_code, 403)
        _, token = self.issue(self.medic, record)
        self.assertEqual(self.scan(token).data['blood_type'], 'O+')

    def test_changing_a_confirmed_blood_type_needs_a_new_lab_result(self):
        self.register()
        blood = MedicalEntry.objects.get(kind='blood_type')
        client = self.as_(self.medic)
        client.patch(f'/api/v1/entries/{blood.pk}/', {'lab_confirmed': True}, format='json')
        client.patch(f'/api/v1/entries/{blood.pk}/', {'name': 'A-'}, format='json')
        blood.refresh_from_db()
        self.assertEqual((blood.value, blood.lab_confirmed), ('A-', False))

    def test_duplicate_check_reveals_nothing_else(self):
        self.sync(self.b)
        response = self.as_(self.volunteer).post(
            '/api/v1/volunteer/check/', {'full_name': 'Awa Testa', 'date_of_birth': '1980-04-02'}, format='json')
        self.assertEqual(response.data, {'possible_match': True})

    def test_volunteer_never_sees_linked_hospital_data(self):
        self.register()
        self.sync(self.a, person={'full_name': 'Kumba Caravano', 'date_of_birth': '1990-01-01',
                                  'allergies': [{'name': 'Latex'}]})
        review = MatchReview.objects.get()
        self.as_(self.medic).post(f'/api/v1/reviews/{review.pk}/', {'decision': 'linked', 'note': 'Same person'}, format='json')
        record = SourceRecord.objects.get(kind='caravan')
        self.assertNotIn('Latex', self.as_(self.volunteer).get(f'/api/v1/volunteer/people/{record.pk}/').content.decode())
        card, _ = self.issue(self.volunteer, record, print_allergies=True)
        self.assertEqual([x['name'] for x in card['allergies']], ['Penicillin'])

    def test_volunteer_cannot_touch_others_entries(self):
        self.register()
        other, record = self.user('vol2', 'volunteer', self.a), SourceRecord.objects.get()
        self.assertEqual(self.as_(other).get(f'/api/v1/volunteer/people/{record.pk}/').status_code, 404)
        self.assertEqual(self.as_(other).post(f'/api/v1/records/{record.pk}/cards/', {}, format='json').status_code, 403)


class Login(Base):
    def login(self, client, username='medic', password=PASSWORD):
        return client.post('/api/v1/login/', {'username': username, 'password': password}, format='json')

    @override_settings(REQUIRE_2FA=True)
    def test_staff_need_a_second_step_and_a_code_works_once(self):
        client = APIClient()
        step = self.login(client)
        self.assertEqual(step.data['step'], 'setup')
        self.assertIsNone(client.get('/api/v1/session/').data['user'])
        self.assertEqual(client.get('/api/v1/patients/').status_code, 403)
        code = totp.code_at(step.data['secret'], int(time.time()) // 30)
        self.assertEqual(client.post('/api/v1/login/code/', {'code': '000000x'}, format='json').status_code, 400)
        self.assertEqual(client.post('/api/v1/login/code/', {'code': code}, format='json').data['step'], 'done')
        self.assertEqual(client.get('/api/v1/patients/').status_code, 200)
        self.medic.refresh_from_db()
        self.assertNotIn(step.data['secret'], self.medic.totp_secret)

        second = APIClient()
        self.assertEqual(self.login(second).data, {'step': 'code'})  # the secret is never shown again
        self.assertEqual(second.post('/api/v1/login/code/', {'code': code}, format='json').status_code, 400)
        with mock.patch.object(totp.time, 'time', return_value=time.time() + 90):
            later = totp.code_at(step.data['secret'], int(time.time()) // 30)
            self.assertEqual(second.post('/api/v1/login/code/', {'code': later}, format='json').status_code, 200)

    @override_settings(REQUIRE_2FA=True)
    def test_starting_again_keeps_the_scanned_code_only_in_that_browser(self):
        client, other = APIClient(), APIClient()
        first = self.login(client).data['secret']
        self.assertEqual(self.login(client).data['secret'], first)
        code = totp.code_at(first, int(time.time()) // 30)
        self.assertNotEqual(self.login(other).data['secret'], first)
        self.assertEqual(client.post('/api/v1/login/code/', {'code': code}, format='json').status_code, 400)
        new = self.login(client).data['secret']
        self.assertNotEqual(new, first)
        code = totp.code_at(new, int(time.time()) // 30)
        self.assertEqual(client.post('/api/v1/login/code/', {'code': code}, format='json').status_code, 200)

    @override_settings(REQUIRE_2FA=True)
    def test_a_used_code_is_explained(self):
        client = APIClient()
        code = totp.code_at(self.login(client).data['secret'], int(time.time()) // 30)
        client.post('/api/v1/login/code/', {'code': code}, format='json')
        self.login(client)
        self.assertIn('already been used', client.post('/api/v1/login/code/', {'code': code}, format='json').data['detail'])
        wrong = f'{(int(code) + 1) % 1000000:06d}'
        self.assertIn('not right', client.post('/api/v1/login/code/', {'code': wrong}, format='json').data['detail'])

    def test_known_totp_value(self):
        secret = 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'  # RFC 6238 test key
        self.assertEqual(totp.code_at(secret, 59 // 30), '287082')

    def test_guessing_passwords_is_stopped(self):
        client = APIClient()
        codes = [self.login(client, password='wrong').status_code for _ in range(11)]
        self.assertEqual((codes[9], codes[10]), (400, 429))

    def test_login_needs_a_csrf_token(self):
        self.assertEqual(self.login(APIClient(enforce_csrf_checks=True)).status_code, 403)

    def test_temporary_password_must_be_replaced(self):
        made = self.as_(self.admin).post('/api/v1/users/', {'username': 'New', 'full_name': 'New Person', 'role': 'medical'},
                                         format='json').data
        client = APIClient()
        self.login(client, 'new', made['temporary_password'])
        self.assertEqual(client.get('/api/v1/patients/').status_code, 403)
        client.post('/api/v1/password/', {'current': made['temporary_password'], 'new': 'a-much-better-one-77'}, format='json')
        self.assertEqual(client.get('/api/v1/patients/').status_code, 200)
        self.as_(self.admin).patch(f'/api/v1/users/{made["id"]}/', {'action': 'close'}, format='json')
        self.assertEqual(client.get('/api/v1/patients/').status_code, 403)


class Admins(Base):
    def test_centre_admin_cannot_reach_beyond_their_centre(self):
        client = self.as_(self.admin)
        names = {u['username'] for u in client.get('/api/v1/users/').data}
        self.assertEqual(names, {'medic', 'vol'})
        for user in (self.medic_b, self.system):
            self.assertEqual(client.patch(f'/api/v1/users/{user.pk}/', {'action': 'close'}, format='json').status_code, 404)
        for role in ('centre_admin', 'system_admin'):
            self.assertEqual(client.post('/api/v1/users/', {'username': 'x', 'full_name': 'X', 'role': role},
                                         format='json').status_code, 400)
        made = client.post('/api/v1/users/', {'username': 'y', 'full_name': 'Y', 'role': 'medical', 'centre': self.b.pk},
                           format='json')
        self.assertEqual(made.data['centre'], self.a.pk)

    def test_new_key_replaces_the_old_one(self):
        data = self.as_(self.system).patch(f'/api/v1/centres/{self.a.pk}/', {'action': 'new_key'}, format='json').data
        url = '/api/v1/sync/versions/'
        self.assertIn(APIClient().get(url, HTTP_AUTHORIZATION=f'Api-Key {self.keys["A"]}').status_code, (401, 403))
        self.assertEqual(APIClient().get(url, HTTP_AUTHORIZATION=f'Api-Key {data["api_key"]}').status_code, 200)

    def test_small_groups_are_hidden_and_names_never_appear(self):
        ConditionMapping.objects.create(centre=self.a, local_name='hbp', icd10='I10')
        for i in range(12):
            self.sync(self.a, f'P{i}', person={
                'national_id': f'N{i}', 'phone': '', 'full_name': 'Person ' + 'abcdefghijkl'[i] * 9,
                'date_of_birth': f'19{50 + i}-01-01', 'conditions': [{'name': 'HBP'}] + [{'name': 'Rare', 'icd10': 'E75'}] * (i < 3)})
        response = self.as_(self.system).get('/api/v1/stats/')
        rows = {r['name']: r for r in response.data['conditions'][0]['rows']}
        self.assertEqual(rows['E75']['label'], 'under 10')
        self.assertIsNone(rows['E75']['count'])
        self.assertEqual(rows['I10']['label'], 'not shown')  # otherwise the small group could be worked out
        self.assertNotIn('Person', response.content.decode())


class Upkeep(Base):
    def test_a_stated_reason_is_checked_by_that_persons_centre(self):
        self.sync(self.b)
        found = self.as_(self.medic).post('/api/v1/patients/find/', {
            'full_name': 'Awa Testa', 'date_of_birth': '1980-04-02', 'reason': 'Unconscious in our clinic'}, format='json')
        self.assertEqual(len(found.data), 1)
        admin, other = self.as_(self.admin), self.as_(self.user('adminb', 'centre_admin', self.b))
        response = admin.get('/api/v1/centre/access/')
        row = response.data['waiting'][0]
        self.assertEqual(row['reason'], 'Unconscious in our clinic')
        self.assertNotIn('Awa', response.content.decode())
        self.assertEqual(other.get('/api/v1/centre/access/').data['waiting'], [])
        path = f'/api/v1/centre/access/{row["id"]}/'
        self.assertEqual(other.post(path, {'review': 'fine'}, format='json').status_code, 404)
        self.assertEqual(admin.post(path, {'review': 'maybe'}, format='json').status_code, 400)
        done = admin.post(path, {'review': 'concern'}, format='json').data
        self.assertEqual((done['waiting'], done['done'][0]['review']), ([], 'concern'))
        self.assertEqual(admin.post(path, {'review': 'fine'}, format='json').status_code, 404)  # can't be rewritten
        self.assertEqual(self.as_(self.medic).get('/api/v1/centre/access/').status_code, 403)

    def test_children_are_asked_again_as_adults(self):
        today = timezone.localdate()
        born, then = today.replace(year=today.year - 19, day=1), f'{today.year - 9}-06-01T09:00:00Z'
        parent = {**CONSENT, 'relationship': 'parent', 'given_at': then}
        pk = self.register(date_of_birth=str(born), consent=parent).data['id']
        self.register(full_name='Still Child', date_of_birth=str(today.replace(year=today.year - 12, day=1)), consent=parent)
        self.register(full_name='Adult Represented', date_of_birth='1970-01-01', consent=parent)
        medic = self.as_(self.medic)
        self.assertEqual([r['id'] for r in medic.get('/api/v1/queue/').data['now_adults']], [pk])
        own = {**CONSENT, 'given_at': timezone.now().isoformat()}
        path = f'/api/v1/records/{pk}/consent/'
        self.assertEqual(self.as_(self.medic_b).post(path, own, format='json').status_code, 403)
        self.assertEqual(medic.post(path, own, format='json').status_code, 204)
        self.assertEqual(medic.get('/api/v1/queue/').data['now_adults'], [])
        self.assertEqual(Consent.objects.filter(source=pk, kind='enrolment').count(), 2)  # history is kept

    def test_old_logs_go_only_when_a_period_is_set(self):
        for days in (400, 10):
            row = ScanLog.objects.create(result='unknown')
            ScanLog.objects.filter(pk=row.pk).update(at=timezone.now() - timedelta(days=days))
        run = lambda **kw: call_command('delete_old_logs', stdout=mock.Mock(), **kw)
        run()
        self.assertEqual(ScanLog.objects.count(), 2)
        with override_settings(KEEP_LOG_DAYS={'scan': 365, 'access': 0, 'audit': 0, 'sync': 0}):
            run(dry_run=True)
            self.assertEqual(ScanLog.objects.count(), 2)
            run()
        self.assertEqual(ScanLog.objects.count(), 1)

    def test_correcting_a_code_also_corrects_stored_records(self):
        self.sync(self.a)
        admin = self.as_(self.admin)
        code = lambda: MedicalEntry.objects.get(kind='condition').icd10
        for wrong_then_right in ('J45', 'I10'):
            data = admin.post('/api/v1/centre/mappings/', {'local_name': 'hbp', 'icd10': wrong_then_right}, format='json').data
            self.assertEqual(code(), wrong_then_right)
        data = admin.delete(f'/api/v1/centre/mappings/{data["mappings"][0]["id"]}/').data
        self.assertEqual((code(), data['unmapped']), ('', ['hbp']))

    def test_health_check_needs_no_login_and_says_nothing_else(self):
        self.assertEqual(APIClient().get('/api/v1/health/').data, {'status': 'ok'})

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_health_check_reports_a_broken_database_over_plain_http(self):
        client = APIClient(raise_request_exception=False)
        self.assertEqual(client.get('/api/v1/health/').status_code, 200)
        self.assertEqual(client.get('/api/v1/session/').status_code, 301)
        with mock.patch('medid.views_open.connection.cursor', side_effect=OperationalError):
            self.assertEqual(client.get('/api/v1/health/').status_code, 500)
