from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from jobs.models import Job
from notifications.models import JobAlert, Notification
from notifications.services import (
    check_alert_matches,
    create_job_alert_notifications,
    get_recent_notifications,
    get_unread_count,
    mark_all_read,
    process_single_alert,
)

User = get_user_model()


class NotificationModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email='test@example.com', password='password123')

    def test_job_alert_properties(self):
        alert = JobAlert.objects.create(
            user=self.user,
            keywords='Python, Django, React',
            location='Bengaluru',
            frequency=JobAlert.Frequency.DAILY,
        )
        self.assertEqual(alert.keyword_list, ['Python', 'Django', 'React'])
        self.assertIn('Python, Django, React', str(alert))

    def test_notification_properties(self):
        notif = Notification.objects.create(
            user=self.user,
            category=Notification.Category.JOB_ALERT,
            title='New Python Role',
            message='A Python developer role was found.',
            link='/jobs/1/',
        )
        self.assertEqual(notif.icon, '🔔')
        self.assertEqual(notif.time_ago, 'just now')
        self.assertFalse(notif.is_read)


class NotificationServiceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email='seeker@example.com', password='password123')
        self.job = Job.objects.create(
            title='Senior Django Developer',
            company_name='TechCorp',
            location='Bengaluru',
            description='We are hiring a Senior Django and Python specialist.',
            created_at=timezone.now(),
        )

    def test_check_alert_matches(self):
        alert = JobAlert.objects.create(
            user=self.user,
            keywords='Django, Python',
            location='Bengaluru',
        )
        matches = list(check_alert_matches(alert))
        self.assertIn(self.job, matches)

    def test_process_single_alert_creates_notification(self):
        alert = JobAlert.objects.create(
            user=self.user,
            keywords='Django',
        )
        count = process_single_alert(alert)
        self.assertGreaterEqual(count, 1)
        self.assertEqual(get_unread_count(self.user), 1)

        recent = get_recent_notifications(self.user)
        self.assertEqual(len(recent), 1)
        self.assertIn('TechCorp', recent[0].message)

        # Mark all read
        mark_all_read(self.user)
        self.assertEqual(get_unread_count(self.user), 0)


class NotificationViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email='seeker2@example.com', password='password123')
        self.client = Client()
        self.client.force_login(self.user)

    def test_alert_list_view_get(self):
        response = self.client.get(reverse('notifications:alert_list'))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'notifications/alert_list.html')

    def test_alert_creation_post(self):
        response = self.client.post(reverse('notifications:alert_list'), {
            'keywords': 'Golang, Kubernetes',
            'location': 'Remote',
            'frequency': 'instant',
            'use_resume_skills': False,
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(JobAlert.objects.filter(user=self.user, keywords='Golang, Kubernetes').exists())

    def test_notification_api_endpoints(self):
        Notification.objects.create(
            user=self.user,
            title='Test Alert',
            message='Sample notification',
        )
        # GET api
        res = self.client.get(reverse('notifications:api_notifications'))
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['unread_count'], 1)
        self.assertEqual(len(data['notifications']), 1)

        # POST mark-all read
        mark_res = self.client.post(
            reverse('notifications:api_mark_read'),
            data={'id': 'all'},
            content_type='application/json',
        )
        self.assertEqual(mark_res.status_code, 200)
        self.assertEqual(get_unread_count(self.user), 0)
