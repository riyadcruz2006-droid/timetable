from django.contrib import admin
from django.urls import path
from core import views


urlpatterns = [
    path('admin/', admin.site.urls),
    path('', views.login_view, name='login'),

    path('principal-register/', views.principal_register, name='principal_register'),
    path(
        'vice-principal-register/',
        views.vice_principal_register,
        name='vice_principal_register',
    ),

    path('dashboard/', views.dashboard, name='dashboard'),
    path('teachers/', views.teacher_management, name='teacher_management'),
    path(
        'teachers/edit/<int:teacher_pk>/',
        views.edit_teacher,
        name='edit_teacher',
    ),
    path(
        'teachers/delete/<int:teacher_pk>/',
        views.delete_teacher,
        name='delete_teacher',
    ),

    path('create-timetable/', views.create_timetable, name='create_timetable'),
    path(
        'general-timetable/',
        views.general_timetable,
        name='general_timetable',
    ),
    path('update-timetable/', views.update_timetable, name='update_timetable'),
    path(
        'api/daily-timetable/',
        views.api_daily_timetable,
        name='api_daily_timetable',
    ),
    path(
        'api/toggle-saturday-full-day/',
        views.api_toggle_saturday_full_day,
        name='toggle_saturday_full_day',
    ),
    path(
        'update-timetable/export/',
        views.export_timetable,
        name='export_timetable',
    ),
    path('records/export-csv/', views.export_records, name='export_records'),
    path('records/', views.records, name='records'),
    path('logout/', views.logout_view, name='logout'),
]
