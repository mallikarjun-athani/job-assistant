from unittest.mock import patch
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from applications.models import ApplicationStatus, JobApplication
from jobs.models import Job
from notifications.models import JobAlert
from resumes.models import CoverLetter, Resume, ResumeScore

from .models import Profile, User, validate_profile_picture_size


class AccountFlowTests(TestCase):
    password = 'Strong-Test-Pass-942!'

    def setUp(self):
        self.client.defaults['HTTP_HOST'] = 'localhost'

    def create_user(self, email='person@example.com', **extra_fields):
        return User.objects.create_user(email=email, password=self.password, **extra_fields)

    def test_registration_creates_profile_and_logs_user_in(self):
        response = self.client.post(
            reverse('register'),
            {
                'first_name': 'Taylor',
                'last_name': 'Reed',
                'email': 'Taylor@example.com',
                'password1': self.password,
                'password2': self.password,
            },
        )

        self.assertRedirects(response, reverse('dashboard'))
        user = User.objects.get(email='taylor@example.com')
        self.assertTrue(user.check_password(self.password))
        self.assertTrue(Profile.objects.filter(user=user).exists())
        self.assertEqual(int(self.client.session['_auth_user_id']), user.pk)

    def test_registration_rejects_duplicate_email_case_insensitively(self):
        self.create_user(email='person@example.com')

        response = self.client.post(
            reverse('register'),
            {
                'first_name': 'Another',
                'last_name': 'Person',
                'email': 'PERSON@example.com',
                'password1': self.password,
                'password2': self.password,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'An account with this email already exists.')
        self.assertEqual(User.objects.count(), 1)

    def test_login_with_valid_credentials(self):
        self.create_user()

        response = self.client.post(
            reverse('login'),
            {'username': 'PERSON@example.com', 'password': self.password},
        )

        self.assertRedirects(response, reverse('dashboard'))

    def test_login_with_invalid_credentials_shows_generic_message(self):
        self.create_user()

        response = self.client.post(
            reverse('login'),
            {'username': 'person@example.com', 'password': 'incorrect-password'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Please enter a correct email and password.')

    def test_dashboard_requires_authentication(self):
        response = self.client.get(reverse('dashboard'))

        self.assertRedirects(
            response,
            f'{reverse("login")}?next={reverse("dashboard")}',
        )

    def test_authenticated_dashboard_shows_account_summary(self):
        user = self.create_user(first_name='Taylor')
        Profile.objects.create(user=user, location='Seattle')
        self.client.force_login(user)

        response = self.client.get(reverse('dashboard'))

        self.assertContains(response, 'Taylor')
        self.assertContains(response, 'person@example.com')

    def test_dashboard_handles_job_alert_without_last_checked_date(self):
        user = self.create_user(email='alert@example.com')
        Profile.objects.create(user=user)
        JobAlert.objects.create(
            user=user,
            keywords='Python, Django',
            location='Bengaluru',
        )
        self.client.force_login(user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Scanning')

    def test_dashboard_lists_a_score_for_every_uploaded_resume(self):
        user = self.create_user()
        self.client.force_login(user)
        first_resume = Resume.objects.create(
            user=user,
            file=SimpleUploadedFile('first.pdf', b'%PDF-1.7 test'),
            original_filename='first.pdf',
            file_type=Resume.FileType.PDF,
            file_size=2048,
            extracted_text='Jordan Candidate',
        )
        second_resume = Resume.objects.create(
            user=user,
            file=SimpleUploadedFile('second.pdf', b'%PDF-1.7 test'),
            original_filename='second.pdf',
            file_type=Resume.FileType.PDF,
            file_size=4096,
            extracted_text='Jordan Candidate',
        )
        ResumeScore.objects.create(resume=first_resume, status=ResumeScore.Status.SCORED, score=58)
        ResumeScore.objects.create(resume=second_resume, status=ResumeScore.Status.SCORED, score=95)

        response = self.client.get(reverse('dashboard'))

        self.assertContains(response, 'first.pdf')
        self.assertContains(response, '58')
        self.assertContains(response, 'second.pdf')
        self.assertContains(response, '95')
        self.assertEqual(len(response.context['scored_resumes']), 2)

    def test_dashboard_explains_scoring_when_not_configured(self):
        user = self.create_user()
        self.client.force_login(user)
        Resume.objects.create(
            user=user,
            file=SimpleUploadedFile('first.pdf', b'%PDF-1.7 test'),
            original_filename='first.pdf',
            file_type=Resume.FileType.PDF,
            file_size=2048,
            extracted_text='Jordan Candidate',
        )

        with patch('accounts.views.is_resume_scoring_configured', return_value=False):
            response = self.client.get(reverse('dashboard'))

        self.assertContains(response, '@veriworkly/ats-engine')
        self.assertFalse(response.context['scoring_configured'])

    def test_dashboard_stat_cards_reflect_real_database_counts(self):
        user = self.create_user(first_name='Taylor')
        Profile.objects.create(user=user)
        self.client.force_login(user)

        response = self.client.get(reverse('dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['applications_sent_count'], 0)
        self.assertEqual(response.context['active_application_count'], 0)
        self.assertEqual(response.context['resume_count'], 0)
        self.assertEqual(response.context['cover_letter_count'], 0)
        self.assertIsInstance(response.context['average_match_score'], int)
        self.assertNotContains(response, 'Mallikarjun_Resume.pdf')
        self.assertNotContains(response, 'Uploaded on 20 Sep 2026')

        other_user = self.create_user(email='other@example.com')
        CoverLetter.objects.create(
            user=other_user,
            job_description='Backend role',
            content='Dear hiring manager',
        )
        JobApplication.objects.create(
            user=other_user,
            job=Job.objects.create(
                provider='adzuna',
                external_id='stat-1',
                title='Backend Engineer',
                company_name='Alpha Labs',
                location='Bangalore',
                description='Python and Django work',
                job_url='https://example.com/jobs/stat-1',
                source='Adzuna',
            ),
            status=ApplicationStatus.APPLIED,
        )

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.context['applications_sent_count'], 0)
        self.assertEqual(response.context['cover_letter_count'], 0)

        own_job = Job.objects.create(
            provider='adzuna',
            external_id='stat-2',
            title='Django Developer',
            company_name='Beta Labs',
            location='Bangalore',
            description='Python Django PostgreSQL role',
            job_url='https://example.com/jobs/stat-2',
            source='Adzuna',
        )
        JobApplication.objects.create(
            user=user,
            job=own_job,
            status=ApplicationStatus.APPLIED,
        )
        JobApplication.objects.create(
            user=user,
            job=Job.objects.create(
                provider='adzuna',
                external_id='stat-3',
                title='Data Engineer',
                company_name='Gamma Labs',
                location='Remote',
                description='Pipeline work',
                job_url='https://example.com/jobs/stat-3',
                source='Adzuna',
            ),
            status=ApplicationStatus.PREPARED,
        )
        CoverLetter.objects.create(
            user=user,
            job_description='Django role',
            content='Dear team',
        )

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.context['applications_sent_count'], 1)
        self.assertEqual(response.context['active_application_count'], 1)
        self.assertEqual(response.context['cover_letter_count'], 1)
        self.assertContains(response, '1 active in pipeline')

    def test_profile_update_changes_only_profile_fields(self):
        user = self.create_user(first_name='Taylor', last_name='Reed')
        Profile.objects.create(user=user)
        self.client.force_login(user)

        response = self.client.post(
            reverse('profile'),
            {
                'first_name': 'Jordan',
                'last_name': 'Reed',
                'email': 'jordan@example.com',
                'phone': '555-0100',
                'location': 'Seattle',
                'bio': 'Software developer',
                'github_url': 'https://github.com/jordan',
                'linkedin_url': 'https://www.linkedin.com/in/jordan',
                'portfolio_url': 'https://jordan.example.com',
            },
        )

        self.assertRedirects(response, reverse('dashboard'))
        user.refresh_from_db()
        user.profile.refresh_from_db()
        self.assertEqual(user.first_name, 'Jordan')
        self.assertEqual(user.email, 'jordan@example.com')
        self.assertEqual(user.profile.phone, '555-0100')
        self.assertEqual(user.profile.location, 'Seattle')
        self.assertTrue(user.check_password(self.password))

    def test_logout_ends_session_and_redirects_to_login(self):
        user = self.create_user()
        self.client.force_login(user)

        response = self.client.post(reverse('logout'))

        self.assertRedirects(response, reverse('login'))
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_password_change_uses_django_password_form(self):
        user = self.create_user()
        self.client.force_login(user)
        new_password = 'New-Strong-Pass-195!'

        response = self.client.post(
            reverse('change_password'),
            {
                'old_password': self.password,
                'new_password1': new_password,
                'new_password2': new_password,
            },
            follow=True,
        )

        self.assertRedirects(response, reverse('change_password'))
        user.refresh_from_db()
        self.assertTrue(user.check_password(new_password))
        self.assertContains(response, 'Your password has been changed.')

    def test_profile_completion_percentage(self):
        user = self.create_user(first_name='Taylor', last_name='Reed')
        profile = Profile.objects.create(user=user)

        self.assertEqual(profile.completion_percentage, 30)

    def test_profile_picture_size_limit(self):
        upload = SimpleUploadedFile('large.png', b'x' * (5 * 1024 * 1024 + 1))

        with self.assertRaises(ValidationError):
            validate_profile_picture_size(upload)
