from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, PasswordChangeView
from django.contrib.messages.views import SuccessMessageMixin
from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils import timezone as django_timezone

from .forms import EmailAuthenticationForm, ProfileForm, RegistrationForm, UserProfileForm
from .models import Profile
from jobs.models import Job
from jobs.services import (
    JobDiscoveryError,
    discover_jobs_for_user,
    fetch_latest_daily_jobs,
    get_latest_analyzed_resume_for_user,
)
from applications.models import ApplicationStatus, JobApplication
from resumes.models import CoverLetter
from resumes.scoring import is_resume_scoring_configured
from notifications.models import JobAlert, Notification


ACTIVE_APPLICATION_STATUSES = [
    ApplicationStatus.APPLIED,
    ApplicationStatus.RESUME_VIEWED,
    ApplicationStatus.RECRUITER_CONTACTED,
    ApplicationStatus.INTERVIEWING,
    ApplicationStatus.OFFER,
]


def _calculate_dashboard_match_score(job, resume_skills, target_roles):
    """Calculate job match percentage based on resume skills & target roles."""
    text = f"{job.title} {job.description} {job.category} {job.location}".lower()
    score = 0

    if resume_skills:
        skill_matches = sum(1 for skill in resume_skills if str(skill).lower() in text)
        score += round((skill_matches / max(1, len(resume_skills))) * 60)
    else:
        score += 30

    if target_roles:
        role_matches = sum(1 for role in target_roles if str(role).lower() in text or any(w.lower() in text for w in str(role).split()))
        if role_matches:
            score += 35
        else:
            score += 15
    else:
        score += 20

    return min(98, max(55, score))


def register(request):
    if request.user.is_authenticated:
        return redirect('dashboard')

    form = RegistrationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            user = form.save()
            Profile.objects.create(user=user)
        login(request, user)
        messages.success(request, 'Your account has been created.')
        return redirect('dashboard')

    return render(request, 'accounts/register.html', {'form': form})


class UserLoginView(LoginView):
    authentication_form = EmailAuthenticationForm
    redirect_authenticated_user = True
    template_name = 'accounts/login.html'


@login_required
def dashboard(request):
    profile, _ = Profile.objects.get_or_create(user=request.user)
    latest_resume = get_latest_analyzed_resume_for_user(request.user)

    detected_roles = []
    resume_skills = []
    if latest_resume and hasattr(latest_resume, 'analysis') and latest_resume.analysis:
        detected_roles = list(latest_resume.analysis.target_roles or [])[:5]
        resume_skills = list(latest_resume.analysis.skills or [])[:10]

    force_refresh = request.GET.get('refresh') in ('1', 'true')
    total_jobs_in_db = Job.objects.count()

    today = django_timezone.now().date()
    jobs_updated_today = Job.objects.filter(last_seen_at__date=today).exists() if total_jobs_in_db > 0 else False

    refresh_success = False
    # Always refresh when explicitly requested; also auto-refresh if DB is empty or stale
    if force_refresh or total_jobs_in_db == 0 or not jobs_updated_today:
        try:
            if latest_resume:
                try:
                    discover_jobs_for_user(request.user)
                    refresh_success = force_refresh
                except JobDiscoveryError:
                    # Resume-based discovery failed (e.g. no location match),
                    # fall back to generic daily fetch so we still get fresh jobs.
                    try:
                        fetch_latest_daily_jobs()
                        refresh_success = force_refresh
                    except Exception:
                        pass
            else:
                fetch_latest_daily_jobs()
                refresh_success = force_refresh
        except Exception:
            pass

    if force_refresh and refresh_success:
        messages.success(request, '🔄 Top matching jobs refreshed with the latest live listings!')

    selected_tag = request.GET.get('tag', 'All Jobs').strip()

    applied_job_ids = JobApplication.objects.filter(user=request.user).values_list('job_id', flat=True)
    today = django_timezone.now().date()

    # Primary: jobs seen today (after fresh API fetch)
    jobs_qs = Job.objects.filter(last_seen_at__date=today).exclude(id__in=applied_job_ids)

    # Fallback: if today has no jobs (e.g., API failed), show last 7 days
    if not jobs_qs.exists():
        from datetime import timedelta
        week_ago = django_timezone.now() - timedelta(days=7)
        jobs_qs = Job.objects.filter(
            last_seen_at__gte=week_ago
        ).exclude(id__in=applied_job_ids)

    # Final fallback: show all jobs
    if not jobs_qs.exists():
        jobs_qs = Job.objects.exclude(id__in=applied_job_ids)

    if selected_tag and selected_tag.lower() != 'all jobs':
        jobs_qs = jobs_qs.filter(
            Q(title__icontains=selected_tag) |
            Q(description__icontains=selected_tag) |
            Q(category__icontains=selected_tag) |
            Q(location__icontains=selected_tag) |
            Q(employment_type__icontains=selected_tag)
        )

    all_jobs = list(jobs_qs.order_by('-last_seen_at', '-posted_at')[:100])
    matching_job_count = jobs_qs.count()

    for job in all_jobs:
        job.match_score = _calculate_dashboard_match_score(job, resume_skills, detected_roles)

    def _job_sort_key(j):
        dt = j.last_seen_at or j.posted_at or j.created_at
        ts = dt.timestamp() if dt else 0
        return (ts, j.match_score)

    all_jobs.sort(key=_job_sort_key, reverse=True)
    matching_jobs = all_jobs[:10]

    average_match_score = None
    skill_checks = []
    if matching_jobs:
        average_match_score = round(sum(job.match_score for job in matching_jobs) / len(matching_jobs))
        top_job = matching_jobs[0]
        haystack = f'{top_job.title} {top_job.description} {top_job.category} {top_job.location}'.lower()
        for skill in resume_skills[:6]:
            skill_checks.append({'name': skill, 'found': str(skill).lower() in haystack})

    dynamic_tags = ['All Jobs']
    for role in detected_roles[:2]:
        if role and role not in dynamic_tags:
            dynamic_tags.append(role)
    for skill in resume_skills[:3]:
        if skill and skill not in dynamic_tags:
            dynamic_tags.append(skill)

    for default_tag in ['Remote', 'Bengaluru', 'Full Stack', 'Hybrid']:
        if len(dynamic_tags) < 8 and default_tag not in dynamic_tags:
            dynamic_tags.append(default_tag)

    recommended_skills = [
        {'name': 'React.js', 'demand': 'High demand', 'icon': '⚛️'},
        {'name': 'Cloud (AWS)', 'demand': 'High demand', 'icon': '☁️'},
        {'name': 'Docker', 'demand': 'High demand', 'icon': '🐳'},
    ]

    recent_applications = JobApplication.objects.filter(user=request.user).select_related('job').order_by('-applied_at')[:5]

    user_applications = JobApplication.objects.filter(user=request.user)
    applications_sent_count = user_applications.exclude(status=ApplicationStatus.PREPARED).count()
    active_application_count = user_applications.filter(status__in=ACTIVE_APPLICATION_STATUSES).count()
    resume_count = request.user.resumes.count()
    analyzed_resume_count = request.user.resumes.filter(analysis__isnull=False).count()
    scored_resumes = list(
        request.user.resumes.select_related('score').order_by('-uploaded_at')[:5]
    )

    return render(
        request,
        'accounts/dashboard.html',
        {
            'profile': profile,
            'matching_job_count': matching_job_count,
            'applications_sent_count': applications_sent_count,
            'active_application_count': active_application_count,
            'resume_count': resume_count,
            'analyzed_resume_count': analyzed_resume_count,
            'cover_letter_count': CoverLetter.objects.filter(user=request.user).count(),
            'scored_resumes': scored_resumes,
            'scoring_configured': is_resume_scoring_configured(),
            'latest_resume': latest_resume,
            'latest_uploaded_resume': request.user.resumes.order_by('-uploaded_at').first(),
            'average_match_score': average_match_score,
            'skill_checks': skill_checks,
            'detected_roles': detected_roles,
            'matching_jobs': matching_jobs,
            'selected_tag': selected_tag,
            'available_tags': dynamic_tags,
            'recommended_skills': recommended_skills,
            'recent_applications': recent_applications,
            'active_alerts': JobAlert.objects.filter(user=request.user, is_active=True)[:5],
            'recent_notifications': Notification.objects.filter(user=request.user).order_by('-created_at')[:4],
        },
    )



@login_required
def profile(request):
    profile, _ = Profile.objects.get_or_create(user=request.user)
    user_form = UserProfileForm(instance=request.user)
    profile_form = ProfileForm(instance=profile)

    if request.method == 'POST':
        user_form = UserProfileForm(request.POST, instance=request.user)
        profile_form = ProfileForm(request.POST, request.FILES, instance=profile)
        if user_form.is_valid() and profile_form.is_valid():
            with transaction.atomic():
                user_form.save()
                profile_form.save()
            messages.success(request, 'Your profile has been updated.')
            return redirect('dashboard')

    return render(
        request,
        'accounts/profile.html',
        {'user_form': user_form, 'profile_form': profile_form, 'profile': profile},
    )


class UserPasswordChangeView(SuccessMessageMixin, PasswordChangeView):
    template_name = 'accounts/change_password.html'
    success_url = reverse_lazy('change_password')
    success_message = 'Your password has been changed.'


def forgot_password(request):
    """Step 1: User enters their email to receive a 6-digit OTP."""
    import random
    from django.core.mail import send_mail
    from django.conf import settings as django_settings

    from .models import PasswordResetOTP, User

    if request.method == 'POST':
        email = request.POST.get('email', '').strip().lower()
        if not email:
            return render(request, 'accounts/forgot_password.html', {'error': 'Please enter your email address.'})

        try:
            user = User.objects.get(email__iexact=email)
        except User.DoesNotExist:
            # Don't reveal whether the email exists — but still show the verify page
            return render(request, 'accounts/forgot_password.html', {
                'error': 'If an account with this email exists, a verification code has been sent.',
            })

        # Generate a 6-digit OTP
        code = f'{random.randint(0, 999999):06d}'

        # Invalidate previous unused OTPs for this user
        PasswordResetOTP.objects.filter(user=user, is_used=False).update(is_used=True)

        # Create new OTP
        PasswordResetOTP.objects.create(user=user, code=code)

        # Send email
        subject = 'AutoApply AI — Password Reset Code'
        message = (
            f'Hello {user.first_name or "there"},\n\n'
            f'Your password reset verification code is:\n\n'
            f'    {code}\n\n'
            f'This code will expire in 10 minutes.\n\n'
            f'If you did not request this, please ignore this email.\n\n'
            f'— AutoApply AI Team'
        )
        try:
            send_mail(
                subject,
                message,
                getattr(django_settings, 'DEFAULT_FROM_EMAIL', 'noreply@autoapply.ai'),
                [user.email],
                fail_silently=False,
            )
        except Exception as e:
            print(f"Email sending failed: {e}")
            return render(request, 'accounts/forgot_password.html', {
                'error': 'Failed to send verification email. Please try again later.',
                'email': email,
            })

        # Store email in session for the verify step
        request.session['reset_email'] = user.email
        request.session.modified = True

        return redirect('verify_reset_code')

    return render(request, 'accounts/forgot_password.html')


def verify_reset_code(request):
    """Step 2: User enters the 6-digit OTP they received."""
    from .models import PasswordResetOTP, User

    email = request.session.get('reset_email')
    if not email:
        return redirect('forgot_password')

    try:
        user = User.objects.get(email__iexact=email)
    except User.DoesNotExist:
        return redirect('forgot_password')

    # Mask email
    parts = email.split('@')
    local = parts[0]
    masked_local = local[:2] + '***' + local[-1:] if len(local) > 3 else local[:1] + '***'
    masked_email = f'{masked_local}@{parts[1]}'

    if request.method == 'POST':
        code = request.POST.get('code', '').strip()

        if not code or len(code) != 6:
            return render(request, 'accounts/verify_code.html', {
                'error': 'Please enter the complete 6-digit code.',
                'masked_email': masked_email,
                'email': email,
            })

        otp = PasswordResetOTP.objects.filter(
            user=user,
            code=code,
            is_used=False,
        ).first()

        if not otp or otp.is_expired:
            return render(request, 'accounts/verify_code.html', {
                'error': 'Invalid or expired code. Please try again or request a new code.',
                'masked_email': masked_email,
                'email': email,
            })

        # Mark OTP as used and allow password reset
        otp.is_used = True
        otp.save(update_fields=['is_used'])
        request.session['reset_verified'] = True
        request.session.modified = True
        print(f"DEBUG: verify_reset_code - Set reset_verified=True, redirecting to reset_password")

        return redirect('reset_password')

    return render(request, 'accounts/verify_code.html', {
        'masked_email': masked_email,
        'email': email,
    })


def reset_password_confirm(request):
    """Step 3: User sets a new password after OTP verification."""
    from .models import User

    email = request.session.get('reset_email')
    verified = request.session.get('reset_verified')
    print(f"DEBUG: reset_password_confirm - email={email}, verified={verified}")

    if not email or not verified:
        print("DEBUG: reset_password_confirm - redirecting to forgot_password because email or verified is false")
        return redirect('forgot_password')

    try:
        user = User.objects.get(email__iexact=email)
    except User.DoesNotExist:
        return redirect('forgot_password')

    if request.method == 'POST':
        new_password = request.POST.get('new_password', '')
        confirm_password = request.POST.get('confirm_password', '')
        errors = []

        if not new_password:
            errors.append('Password is required.')
        elif len(new_password) < 8:
            errors.append('Password must be at least 8 characters long.')

        if new_password != confirm_password:
            errors.append('Passwords do not match.')

        # Django validators
        if not errors:
            from django.contrib.auth.password_validation import validate_password
            from django.core.exceptions import ValidationError
            try:
                validate_password(new_password, user=user)
            except ValidationError as e:
                errors.extend(e.messages)

        if errors:
            return render(request, 'accounts/reset_password.html', {'errors': errors})

        user.set_password(new_password)
        user.save()

        # Clean up session
        request.session.pop('reset_email', None)
        request.session.pop('reset_verified', None)

        messages.success(request, 'Your password has been reset successfully. Please log in with your new password.')
        return redirect('login')

    return render(request, 'accounts/reset_password.html')

