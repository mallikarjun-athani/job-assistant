from django import forms

from .models import ApplicationStatus, JobApplication


class ApplicationStatusForm(forms.ModelForm):
    class Meta:
        model = JobApplication
        fields = ['status']
        widgets = {
            'status': forms.Select(
                attrs={'class': 'status-select'},
            ),
        }

    def clean_status(self):
        value = self.cleaned_data['status']
        if value not in ApplicationStatus.values:
            raise forms.ValidationError('Select a valid application status.')
        return value


class ApplicationNoteForm(forms.Form):
    note = forms.CharField(
        label='Note',
        max_length=2000,
        widget=forms.Textarea(
            attrs={
                'rows': 3,
                'placeholder': 'e.g. Called the recruiter, asked about notice period.',
                'class': 'note-input',
            },
        ),
    )


class ApplicationDetailsForm(forms.ModelForm):
    class Meta:
        model = JobApplication
        fields = ['resume', 'apply_channel', 'match_score', 'follow_up_on', 'follow_up_note', 'cover_letter', 'notes']
        widgets = {
            'resume': forms.Select(attrs={'class': 'field-input'}),
            'apply_channel': forms.Select(attrs={'class': 'field-input'}),
            'match_score': forms.NumberInput(attrs={'min': 0, 'max': 100, 'class': 'field-input'}),
            'follow_up_on': forms.DateInput(attrs={'type': 'date', 'class': 'field-input'}),
            'follow_up_note': forms.TextInput(
                attrs={'placeholder': 'e.g. Follow up if no reply', 'class': 'field-input'},
            ),
            'cover_letter': forms.Textarea(attrs={'rows': 6, 'class': 'field-input'}),
            'notes': forms.Textarea(attrs={'rows': 4, 'class': 'field-input'}),
        }

    def clean_match_score(self):
        value = self.cleaned_data.get('match_score')
        if value in (None, ''):
            return None
        if not 0 <= value <= 100:
            raise forms.ValidationError('Match score must be between 0 and 100.')
        return value
