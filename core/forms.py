from django import forms

from .models import CustomUser


class LoginForm(forms.Form):
    email = forms.EmailField(
        required=False,
        label='Email ID',
        widget=forms.EmailInput(attrs={
            'placeholder': 'Enter your email ID',
            'autocomplete': 'email',
        }),
    )
    username = forms.CharField(
        label='Username',
        widget=forms.TextInput(attrs={
            'placeholder': 'Enter your username',
            'autocomplete': 'username',
        }),
    )
    password = forms.CharField(
        strip=False,
        label='Password',
        widget=forms.PasswordInput(attrs={
            'placeholder': 'Enter your password',
            'autocomplete': 'current-password',
        }),
    )
    role = forms.ChoiceField(
        label='Role selection',
        choices=(('', 'Select your role'),) + tuple(CustomUser.ROLE_CHOICES),
    )
