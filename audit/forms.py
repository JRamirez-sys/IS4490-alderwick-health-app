from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone


class AuditReviewMonthForm(forms.Form):
    month = forms.DateField(
        label="Audit month",
        input_formats=["%Y-%m"],
        widget=forms.DateInput(attrs={"type": "month"}, format="%Y-%m"),
    )

    def clean_month(self):
        month = self.cleaned_data["month"]
        if month >= timezone.localdate().replace(day=1):
            raise ValidationError("Select a completed month.")
        return month
