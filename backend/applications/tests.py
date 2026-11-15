from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from jobs.models import Job

from .models import ApplicationEvent, ApplicationStatus, JobApplication
from .services import application_stats, change_status, start_tracking, status_counts


class ApplicationTrackingTests(TestCase):
    password = 'Strong-Test-Pass-942!'

    def setUp(self):
        self.client.defaults['HTTP_HOST'] = 'localhost'
        self.user = User.objects.create_user(email='seeker@example.com', password=self.password)
        self.other_user = User.objects.create_user(email='other@example.com', password=self.password)
        self.job = self.create_job()
        self.other_job = self.create_job(title='Data Analyst', company_name='Infosys')

    def create_job(self, title='Python Developer', company_name='TCS'):
        return Job.objects.create(
            provider='test',
            external_id=f'{company_name}-{title}',
            title=title,
            company_name=company_name,
            location='Bengaluru, India',
            description='Python Django REST API role',
            job_url='https://example.com/jobs/1',
        )

    def login(self, user=None):
        self.client.force_login(user or self.user)

    def track(self, job=None, status=ApplicationStatus.APPLIED, user=None):
        application, _ = start_tracking(user or self.user, job or self.job, status=status)
        return application

    def test_track_application_creates_record_and_created_event(self):
        application = self.track()

        self.assertEqual(application.status, ApplicationStatus.APPLIED)
        self.assertIsNotNone(application.sent_at)
        self.assertTrue(
            ApplicationEvent.objects.filter(
                application=application,
                event_type=ApplicationEvent.EventType.CREATED,
                to_status=ApplicationStatus.APPLIED,
            ).exists()
        )

    def test_track_application_is_idempotent_per_user_and_job(self):
        first, created_first = start_tracking(self.user, self.job)
        second, created_second = start_tracking(self.user, self.job)

        self.assertTrue(created_first)
        self.assertFalse(created_second)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(JobApplication.objects.filter(user=self.user).count(), 1)

    def test_prepared_application_has_no_sent_at(self):
        application = self.track(status=ApplicationStatus.PREPARED)

        self.assertIsNone(application.sent_at)
        self.assertFalse(application.is_open is False)

    def test_change_status_records_transition_and_stamps_sent_at(self):
        application = self.track(status=ApplicationStatus.PREPARED)

        self.assertTrue(change_status(application, ApplicationStatus.RESUME_VIEWED, 'Opened by HR'))

        application.refresh_from_db()
        self.assertEqual(application.status, ApplicationStatus.RESUME_VIEWED)
        self.assertIsNotNone(application.sent_at)
        event = ApplicationEvent.objects.filter(
            application=application,
            event_type=ApplicationEvent.EventType.STATUS_CHANGED,
        ).get()
        self.assertEqual(event.from_status, ApplicationStatus.PREPARED)
        self.assertEqual(event.to_status, ApplicationStatus.RESUME_VIEWED)
        self.assertEqual(event.message, 'Opened by HR')
        self.assertIn('Resume Viewed', event.status_transition_label)

    def test_change_status_ignores_unknown_or_unchanged_status(self):
        application = self.track()

        self.assertFalse(change_status(application, ApplicationStatus.APPLIED))
        self.assertFalse(change_status(application, 'ghosted'))
        self.assertEqual(JobApplication.objects.filter(user=self.user).count(), 1)

    def test_pipeline_state_marks_completed_and_current_stages(self):
        application = self.track(status=ApplicationStatus.PREPARED)
        change_status(application, ApplicationStatus.RESUME_VIEWED)
        application.refresh_from_db()

        states = [state for _value, _label, _icon, state in application.pipeline_state]
        self.assertEqual(states, ['done', 'done', 'current', 'todo', 'todo', 'todo'])

    def test_rejected_application_freezes_at_last_reached_stage(self):
        application = self.track()
        change_status(application, ApplicationStatus.RECRUITER_CONTACTED)
        change_status(application, ApplicationStatus.REJECTED, 'Role filled internally')
        application.refresh_from_db()

        states = [state for _value, _label, _icon, state in application.pipeline_state]
        self.assertEqual(states, ['done', 'done', 'done', 'stopped', 'todo', 'todo'])
        self.assertFalse(application.is_open)

    def test_stats_and_status_counts_cover_the_pipeline(self):
        self.track(status=ApplicationStatus.APPLIED)
        self.track(job=self.other_job, status=ApplicationStatus.INTERVIEWING)
        rejected = self.track(job=self.create_job(title='QA Engineer', company_name='Wipro'))
        change_status(rejected, ApplicationStatus.REJECTED)

        queryset = JobApplication.objects.filter(user=self.user)
        counts = status_counts(queryset)
        self.assertEqual(counts['all'], 3)
        self.assertEqual(counts[ApplicationStatus.INTERVIEWING], 1)
        self.assertEqual(counts[ApplicationStatus.REJECTED], 1)
        self.assertEqual(counts['open'], 2)

        stats = application_stats(queryset)
        self.assertEqual(stats['total'], 3)
        self.assertEqual(stats['interviews'], 1)
        self.assertEqual(stats['rejected'], 1)
        self.assertEqual(stats['awaiting'], 1)
        self.assertEqual(stats['response_rate'], 33)


class ApplicationViewTests(TestCase):
    password = 'Strong-Test-Pass-942!'

    def setUp(self):
        self.client.defaults['HTTP_HOST'] = 'localhost'
        self.user = User.objects.create_user(email='seeker@example.com', password=self.password)
        self.other_user = User.objects.create_user(email='other@example.com', password=self.password)
        self.job = Job.objects.create(
            provider='test',
            external_id='tcs-python',
            title='Python Developer',
            company_name='TCS',
            location='Bengaluru, India',
            description='Python Django role',
            job_url='https://example.com/jobs/1',
        )
        self.application = start_tracking(self.user, self.job, status=ApplicationStatus.APPLIED)[0]

    def test_list_requires_login(self):
        response = self.client.get(reverse('applications:application_list'))

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('login'), response.url)

    def test_list_shows_only_own_applications(self):
        start_tracking(self.other_user, self.job, status=ApplicationStatus.INTERVIEWING)
        self.client.force_login(self.user)

        response = self.client.get(reverse('applications:application_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Python Developer')
        self.assertEqual(len(response.context['applications']), 1)
        self.assertEqual(response.context['stats']['total'], 1)

    def test_list_filters_by_status_tab(self):
        second = start_tracking(
            self.user,
            Job.objects.create(
                provider='test',
                external_id='zoho-django',
                title='Backend Developer',
                company_name='ZOHO',
                job_url='https://example.com/jobs/2',
            ),
            status=ApplicationStatus.INTERVIEWING,
        )[0]
        self.client.force_login(self.user)

        response = self.client.get(reverse('applications:application_list'), {'status': ApplicationStatus.INTERVIEWING})

        self.assertEqual(list(response.context['applications']), [second])

    def test_list_search_matches_company_and_title(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('applications:application_list'), {'q': 'tcs'})

        self.assertEqual(list(response.context['applications']), [self.application])

    def test_detail_is_scoped_to_owner(self):
        self.client.force_login(self.other_user)

        response = self.client.get(
            reverse('applications:application_detail', args=[self.application.pk])
        )

        self.assertEqual(response.status_code, 404)

    def test_detail_renders_pipeline_timeline_and_forms(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('applications:application_detail', args=[self.application.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Application pipeline')
        self.assertContains(response, 'Activity timeline')
        self.assertContains(response, 'Application Sent')

    def test_track_view_creates_application_and_redirects(self):
        job = Job.objects.create(
            provider='test',
            external_id='accenture-data',
            title='Data Engineer',
            company_name='Accenture',
            job_url='https://example.com/jobs/3',
        )
        self.client.force_login(self.user)

        response = self.client.post(reverse('applications:track', args=[job.pk]))

        application = JobApplication.objects.get(user=self.user, job=job)
        self.assertRedirects(response, reverse('applications:application_detail', args=[application.pk]))
        self.assertEqual(application.status, ApplicationStatus.APPLIED)
        self.assertIsNone(application.match_score)

    def test_track_view_accepts_prepared_status_and_channel(self):
        job = Job.objects.create(
            provider='test',
            external_id='cognizant-support',
            title='Support Engineer',
            company_name='Cognizant',
            job_url='https://example.com/jobs/4',
        )
        self.client.force_login(self.user)

        self.client.post(
            reverse('applications:track', args=[job.pk]),
            {'status': ApplicationStatus.PREPARED, 'apply_channel': 'referral'},
        )

        application = JobApplication.objects.get(user=self.user, job=job)
        self.assertEqual(application.status, ApplicationStatus.PREPARED)
        self.assertEqual(application.apply_channel, 'referral')
        self.assertIsNone(application.sent_at)

    def test_update_status_moves_application_and_logs_event(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('applications:application_update_status', args=[self.application.pk]),
            {'status': ApplicationStatus.INTERVIEWING, 'message': 'R1 scheduled'},
        )

        self.assertRedirects(
            response,
            reverse('applications:application_detail', args=[self.application.pk]),
        )
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, ApplicationStatus.INTERVIEWING)
        self.assertTrue(
            ApplicationEvent.objects.filter(
                application=self.application,
                event_type=ApplicationEvent.EventType.STATUS_CHANGED,
                message='R1 scheduled',
            ).exists()
        )

    def test_update_status_rejects_invalid_status(self):
        self.client.force_login(self.user)

        self.client.post(
            reverse('applications:application_update_status', args=[self.application.pk]),
            {'status': 'hired'},
        )

        self.application.refresh_from_db()
        self.assertEqual(self.application.status, ApplicationStatus.APPLIED)

    def test_update_status_cannot_touch_other_users_application(self):
        self.client.force_login(self.other_user)

        response = self.client.post(
            reverse('applications:application_update_status', args=[self.application.pk]),
            {'status': ApplicationStatus.OFFER},
        )

        self.assertEqual(response.status_code, 404)
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, ApplicationStatus.APPLIED)

    def test_add_note_creates_timeline_event(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('applications:application_add_note', args=[self.application.pk]),
            {'note': 'Recruiter asked for notice period.'},
        )

        self.assertRedirects(
            response,
            reverse('applications:application_detail', args=[self.application.pk]),
        )
        event = ApplicationEvent.objects.get(
            application=self.application,
            event_type=ApplicationEvent.EventType.NOTE,
        )
        self.assertEqual(event.message, 'Recruiter asked for notice period.')

    def test_add_note_rejects_blank_note(self):
        self.client.force_login(self.user)

        self.client.post(
            reverse('applications:application_add_note', args=[self.application.pk]),
            {'note': '   '},
        )

        self.assertFalse(
            ApplicationEvent.objects.filter(
                application=self.application,
                event_type=ApplicationEvent.EventType.NOTE,
            ).exists()
        )

    def test_update_details_saves_channel_match_score_and_reminder(self):
        follow_up = timezone.localdate() + timedelta(days=3)
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('applications:application_update_details', args=[self.application.pk]),
            {
                'resume': '',
                'apply_channel': 'linkedin',
                'match_score': 88,
                'follow_up_on': follow_up.isoformat(),
                'follow_up_note': 'Ping on Monday',
                'cover_letter': 'Dear hiring team, ...',
                'notes': 'Referred by Anand.',
            },
        )

        self.assertRedirects(
            response,
            reverse('applications:application_detail', args=[self.application.pk]),
        )
        self.application.refresh_from_db()
        self.assertEqual(self.application.apply_channel, 'linkedin')
        self.assertEqual(self.application.match_score, 88)
        self.assertEqual(self.application.follow_up_on, follow_up)
        self.assertEqual(self.application.follow_up_note, 'Ping on Monday')
        self.assertFalse(self.application.follow_up_overdue)
        self.assertTrue(
            ApplicationEvent.objects.filter(
                application=self.application,
                event_type=ApplicationEvent.EventType.REMINDER_SET,
            ).exists()
        )

    def test_update_details_rejects_out_of_range_match_score(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('applications:application_update_details', args=[self.application.pk]),
            {'resume': '', 'apply_channel': 'email', 'match_score': 150},
        )

        self.application.refresh_from_db()
        self.assertIsNone(self.application.match_score)
        self.assertEqual(response.status_code, 302)

    def test_overdue_follow_up_is_flagged(self):
        JobApplication.objects.filter(pk=self.application.pk).update(
            follow_up_on=timezone.localdate() - timedelta(days=2)
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('applications:application_detail', args=[self.application.pk])
        )

        self.assertTrue(response.context['application'].follow_up_overdue)
        self.assertContains(response, 'Follow-up was due')

    def test_delete_requires_confirmation_then_removes_application(self):
        self.client.force_login(self.user)

        confirm = self.client.get(
            reverse('applications:application_delete', args=[self.application.pk])
        )
        self.assertEqual(confirm.status_code, 200)

        response = self.client.post(
            reverse('applications:application_delete', args=[self.application.pk])
        )

        self.assertRedirects(response, reverse('applications:application_list'))
        self.assertFalse(JobApplication.objects.filter(pk=self.application.pk).exists())
        self.assertFalse(ApplicationEvent.objects.filter(application_id=self.application.pk).exists())

    def test_delete_cannot_remove_other_users_application(self):
        self.client.force_login(self.other_user)

        response = self.client.post(
            reverse('applications:application_delete', args=[self.application.pk])
        )

        self.assertEqual(response.status_code, 404)
        self.assertTrue(JobApplication.objects.filter(pk=self.application.pk).exists())
