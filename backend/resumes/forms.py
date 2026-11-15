from django import forms

from ai_assistant.services import MAX_JOB_DESCRIPTION_CHARS

from .models import Resume


class ResumeUploadForm(forms.ModelForm):
    class Meta:
        model = Resume
        fields = ['file']
        labels = {'file': 'Choose Resume'}
        widgets = {'file': forms.ClearableFileInput(attrs={'accept': '.pdf,.docx'})}


class CoverLetterForm(forms.Form):
    MIN_JOB_DESCRIPTION_LENGTH = 50
    MAX_JOB_DESCRIPTION_LENGTH = MAX_JOB_DESCRIPTION_CHARS

    job_description = forms.CharField(
        label='Job Description',
        max_length=MAX_JOB_DESCRIPTION_LENGTH,
        widget=forms.Textarea(
            attrs={
                'rows': 10,
                'placeholder': (
                    'Paste the full job description here - title, company, responsibilities, '
                    'requirements and nice-to-haves. The more detail you paste, the more '
                    'tailored the cover letter will be.'
                ),
                'class': 'field-input',
            },
        ),
        help_text='Paste the job description exactly as it appears on the job posting.',
    )
    resume = forms.ModelChoiceField(
        label='Use Resume',
        required=False,
        queryset=Resume.objects.none(),
        widget=forms.Select(attrs={'class': 'field-input'}),
        help_text=(
            'Optional. The most recently uploaded resume is used by default so the letter '
            'only references facts from your resume.'
        ),
    )
    job_pk = forms.IntegerField(
        required=False,
        widget=forms.HiddenInput(),
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        resumes = Resume.objects.filter(user=user).order_by('-uploaded_at') if user else Resume.objects.none()
        self.fields['resume'].queryset = resumes
        if not self.is_bound and resumes.exists():
            self.fields['resume'].initial = resumes.first()

    def clean_job_description(self):
        value = self.cleaned_data['job_description']
        normalized = ' '.join(value.split())
        if len(normalized) < self.MIN_JOB_DESCRIPTION_LENGTH:
            raise forms.ValidationError(
                'Paste a more complete job description (at least 50 characters) so the '
                'cover letter can be tailored accurately.'
            )
        return value
