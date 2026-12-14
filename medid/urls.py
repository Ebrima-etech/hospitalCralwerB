from django.urls import path

from . import views_admin as admin
from . import views_care as care
from . import views_open as open_

urlpatterns = [
    path('health/', open_.Health.as_view()),
    path('scan/', open_.Scan.as_view()),
    path('sync/events/', open_.SyncEvents.as_view()),
    path('sync/versions/', open_.SyncVersions.as_view()),

    path('session/', open_.Session.as_view()),
    path('login/', open_.Login.as_view()),
    path('login/code/', open_.LoginCode.as_view()),
    path('password/', open_.Password.as_view()),

    path('patients/', care.Patients.as_view()),
    path('patients/find/', care.FindPatient.as_view()),
    path('patients/by-card/', care.FindByCard.as_view()),
    path('patients/<uuid:pk>/', care.PatientDetail.as_view()),
    path('queue/', care.Queue.as_view()),
    path('records/<int:pk>/verify/', care.VerifyRecord.as_view()),
    path('records/<int:pk>/flag/', care.FlagRecord.as_view()),
    path('records/<int:pk>/split/', care.SplitRecord.as_view()),
    path('records/<int:pk>/consent/', care.RenewConsent.as_view()),
    path('records/<int:pk>/withdraw/', care.WithdrawRecord.as_view()),
    path('records/<int:pk>/cards/', care.IssueCard.as_view()),
    path('entries/<int:pk>/', care.EntryDetail.as_view()),
    path('reviews/<int:pk>/', care.DecideReview.as_view()),
    path('cards/<int:pk>/', care.CardDetail.as_view()),

    path('volunteer/check/', care.DuplicateCheck.as_view()),
    path('volunteer/people/', care.VolunteerPeople.as_view()),
    path('volunteer/people/<int:pk>/', care.VolunteerPerson.as_view()),

    path('centre/', admin.MyCentre.as_view()),
    path('centre/mappings/', admin.Mappings.as_view()),
    path('centre/mappings/<int:pk>/', admin.Mappings.as_view()),
    path('centre/access/', admin.EmergencyAccess.as_view()),
    path('centre/access/<int:pk>/', admin.EmergencyAccess.as_view()),
    path('users/', admin.Users.as_view()),
    path('users/<int:pk>/', admin.UserDetail.as_view()),
    path('centres/', admin.Centres.as_view()),
    path('centres/<int:pk>/', admin.CentreDetail.as_view()),
    path('stats/', admin.Stats.as_view()),
    path('logs/', admin.Logs.as_view()),
]
