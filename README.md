# Medical ID: backend

The central API and database from implementation plan v1.1. Django 6.1 and Django REST Framework.
The web app is in the `hospitalCralwerF` repository.

## Run it locally

```powershell
python -m venv venv
venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env      # set SECRET_KEY, INTERNAL_KEY and DEBUG=True
venv\Scripts\python manage.py migrate
venv\Scripts\python manage.py seed_demo   # made-up patients and accounts
venv\Scripts\python manage.py runserver 127.0.0.1:8100
venv\Scripts\python manage.py test
```

The demo accounts are listed at the top of `medid/management/commands/seed_demo.py`.

## Where things are

| File in `medid/` | What it does |
|---|---|
| `models.py` | Data model. A patient is a group of source records, so a wrong link can be undone |
| `intake.py` | Checks and stores data from the hospital sync and from volunteers |
| `matching.py` | Decides when two records may be the same person |
| `profile.py` | What the public, staff and volunteers each see |
| `permissions.py` | Roles, and access to another centre's patients |
| `views_open.py` | Card scans, sync, login |
| `views_care.py` | Staff, volunteers and cards |
| `views_admin.py` | Centre and system admins |

## Hospital sync

`POST /api/v1/sync/events/` with `Authorization: Api-Key <the centre's key>`. At most 200 events and 8 MB per request.

```json
{"events": [{
  "event_id": "unique-per-change",
  "action": "upsert",
  "local_id": "P1024",
  "version": 7,
  "consent": {"given_by": "Awa Example", "relationship": "self", "wording_version": "1", "given_at": "2026-12-01T10:00:00Z"},
  "patient": {
    "full_name": "Awa Example", "date_of_birth": "1980-04-02", "dob_estimated": false,
    "phone": "", "national_id": "", "address": "", "photo": "<base64 JPEG or PNG>", "card_token": "",
    "blood_type": {"value": "O+", "lab_confirmed": true, "recorded_on": "2026-11-30"},
    "allergies": [{"name": "Penicillin"}],
    "conditions": [{"name": "HBP", "icd10": "I10"}],
    "medications": [{"name": "Amlodipine 5 mg"}],
    "emergency_contacts": [{"name": "Ebou Example", "relationship": "Brother", "phone": "000 0000"}]
  }
}]}
```

- Always send the whole patient. An upsert replaces what that hospital sent before.
- `version` must go up with every change to that patient. Older versions are ignored.
- Other actions: `delete`, `withdraw` (consent withdrawn) and `merge` (with `"into": "<local_id that stays>"`).
- Each result is `applied`, `duplicate`, `stale` or `error`. Retry only errors and failed requests.
- `GET /api/v1/sync/versions/` returns the stored versions for the nightly check, and which fields the centre has switched off.

## Before real patients

Plan v1.1 requires decisions D1 to D7 and the legal check first. To put it online, follow
[RENDER.md](RENDER.md) for Render, or [DEPLOY.md](DEPLOY.md) for your own server.
With `DEBUG=False` the backend refuses to start on unsafe settings and says which ones.

Not built yet: the sync module inside the hospital software, the offline caravan app, SMS on scan,
automatic deletion of old patient records (only logs have a retention period), cards printed before they are assigned,
and location in scan logs (only the shortened network address is kept).
