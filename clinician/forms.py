from django import forms

from clinic.forms import DateInput, StyledFormMixin
from clinic.models import Allergy, Visit


class AbsenceDocumentForm(StyledFormMixin, forms.Form):
    patient_name = forms.CharField(max_length=160, label="Patient name")
    absence_start = forms.DateField(label="First day to excuse", widget=DateInput())
    absence_end = forms.DateField(label="Last day to excuse", widget=DateInput())
    return_date = forms.DateField(
        required=False,
        label="Expected return date (optional)",
        widget=DateInput(),
    )
    draft_text = forms.CharField(
        max_length=1600,
        label="Note wording",
        widget=forms.Textarea(attrs={"rows": 5}),
    )

    def clean(self):
        cleaned_data = super().clean()
        start = cleaned_data.get("absence_start")
        end = cleaned_data.get("absence_end")
        return_date = cleaned_data.get("return_date")
        if start and end and end < start:
            self.add_error("absence_end", "The last day cannot be before the first day.")
        if end and return_date and return_date < end:
            self.add_error("return_date", "The return date cannot be before the last day to excuse.")
        return cleaned_data


class MedicationTemplateForm(StyledFormMixin, forms.Form):
    patient_name = forms.CharField(max_length=160, label="Patient name")
    medication = forms.CharField(max_length=120, label="Medication")
    strength = forms.CharField(max_length=100, label="Strength")
    directions = forms.CharField(
        max_length=300,
        label="Directions",
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    quantity = forms.CharField(max_length=60, label="Quantity")
    refills = forms.IntegerField(min_value=0, max_value=99, initial=0, label="Refills")
    pharmacy = forms.CharField(max_length=160, required=False, label="Pharmacy (optional)")


class AllergyForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Allergy
        fields = ["substance", "reaction", "severity"]
        labels = {
            "substance": "Allergen",
            "reaction": "Reaction (optional)",
            "severity": "Severity",
        }

    def __init__(self, *args, patient, **kwargs):
        self.patient = patient
        super().__init__(*args, **kwargs)

    def clean_substance(self):
        substance = self.cleaned_data["substance"].strip()
        if self.patient.allergies.filter(substance__iexact=substance).exists():
            raise forms.ValidationError("This allergy is already recorded.")
        return substance


class VisitNoteForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Visit
        fields = [
            "chief_complaint",
            "blood_pressure",
            "heart_rate",
            "temperature_f",
            "weight_lb",
            "height_in",
            "oxygen_saturation",
            "subjective",
            "objective",
            "assessment",
            "plan",
            "patient_instructions",
        ]
        labels = {
            "temperature_f": "Temp (F)",
            "weight_lb": "Weight (lb)",
            "height_in": "Height (in)",
            "oxygen_saturation": "SpO2 (%)",
            "heart_rate": "Heart rate",
            "patient_instructions": "After-visit summary for patient",
        }
        widgets = {
            "subjective": forms.Textarea(attrs={"rows": 5}),
            "objective": forms.Textarea(attrs={"rows": 5}),
            "assessment": forms.Textarea(attrs={"rows": 4}),
            "plan": forms.Textarea(attrs={"rows": 4}),
            "patient_instructions": forms.Textarea(attrs={"rows": 4}),
        }

    def clean_blood_pressure(self):
        value = self.cleaned_data.get("blood_pressure", "").strip()
        if value:
            parts = value.split("/")
            if len(parts) != 2 or not all(p.strip().isdigit() for p in parts):
                raise forms.ValidationError("Enter blood pressure as systolic/diastolic, e.g. 120/80.")
        return value


class ReplyForm(StyledFormMixin, forms.Form):
    body = forms.CharField(widget=forms.Textarea(attrs={"rows": 5}), label="Reply to patient", max_length=4000)
