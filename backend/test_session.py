import os
import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

from django.conf import settings
settings.ALLOWED_HOSTS = ['testserver']

from django.test import Client
from accounts.models import PasswordResetOTP
from unittest.mock import patch

c = Client()
print("--- Step 1: POST forgot-password ---")
with patch('django.core.mail.send_mail') as mock_send:
    response = c.post('/forgot-password/', {'email': 'athanimallikarjun7@gmail.com'})
print("Response:", response.status_code, response.url if hasattr(response, 'url') else 'No redirect')

otp = PasswordResetOTP.objects.first()
print("Generated OTP:", otp.code)

print("--- Step 2: POST verify-code ---")
response2 = c.post('/verify-code/', {'code': otp.code})
print("Response:", response2.status_code, response2.url if hasattr(response2, 'url') else 'No redirect')

print("--- Step 3: GET reset-password ---")
response3 = c.get('/reset-password/')
print("Response:", response3.status_code, response3.url if hasattr(response3, 'url') else 'No redirect')
