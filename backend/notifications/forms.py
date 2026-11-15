from django import forms

from .models import JobAlert


class JobAlertForm(forms.ModelForm):
    class Meta:
        model = JobAlert
        fields = ['keywords', 'location', 'employment_type', 'experience_level', 'use_resume_skills', 'frequency']
        widgets = {
            'keywords': forms.TextInput(attrs={
                'class': 'field-input',
                'placeholder': 'e.g. Python, Django, React, Machine Learning',
            }),
            'location': forms.TextInput(attrs={
                'class': 'field-input',
                'placeholder': 'e.g. Bengaluru, Remote, India',
            }),
            'employment_type': forms.Select(
                choices=[
                    ('', 'Any'),
                    ('Full-time', 'Full-time'),
                    ('Part-time', 'Part-time'),
                    ('Contract', 'Contract'),
                    ('Remote', 'Remote'),
                    ('Internship', 'Internship'),
                ],
                attrs={'class': 'field-input'},
            ),
            'experience_level': forms.Select(
                choices=[
                    ('', 'Any'),
                    ('Fresher', 'Fresher / Entry Level'),
                    ('Mid', 'Mid Level'),
                    ('Senior', 'Senior'),
                    ('Experienced', 'Experienced'),
                ],
                attrs={'class': 'field-input'},
            ),
            'frequency': forms.Select(attrs={'class': 'field-input'}),
            'use_resume_skills': forms.CheckboxInput(attrs={'class': 'field-checkbox'}),
        }

    def clean_keywords(self):
        value = self.cleaned_data.get('keywords', '').strip()
        if not value:
            raise forms.ValidationError('Enter at least one keyword for the alert.')
        keywords = [kw.strip() for kw in value.split(',') if kw.strip()]
        if len(keywords) > 20:
            raise forms.ValidationError('Maximum 20 keywords are allowed.')
        return ', '.join(keywords)
