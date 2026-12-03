from django import forms

from clinic.models import InsurancePlan, Office, Provider, Specialty

from .models import ChatContactRequest


class ChatContactForm(forms.ModelForm):
    # Honeypot: hidden from people, often filled in by spam bots.
    website = forms.CharField(required=False)

    class Meta:
        model = ChatContactRequest
        fields = ["name", "email", "phone", "message"]

    def clean_message(self):
        message = self.cleaned_data["message"].strip()
        if not message:
            raise forms.ValidationError("Please type your question.")
        return message

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("email") and not cleaned.get("phone"):
            raise forms.ValidationError("Please give us an email address or phone number so we can reach you.")
        return cleaned

    @property
    def is_spam(self):
        return bool(self.cleaned_data.get("website"))


class PublicProviderConciergeForm(forms.Form):
    specialty = forms.ChoiceField(label="Specialty", required=False)
    office = forms.ChoiceField(label="Location", required=False)
    insurance = forms.ChoiceField(label="Insurance plan", required=False)
    language = forms.ChoiceField(label="Provider language", required=False)
    telehealth = forms.ChoiceField(label="Video visits", required=False)
    accepting_new_patients = forms.ChoiceField(label="Accepting new patients", required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        active_providers = Provider.objects.filter(is_active=True)
        self.fields["specialty"].choices = [("", "Any specialty")] + list(
            Specialty.objects.filter(providers__in=active_providers)
            .distinct()
            .order_by("name")
            .values_list("slug", "name")
        )
        self.fields["office"].choices = [("", "Any location")] + list(
            Office.objects.filter(providers__in=active_providers)
            .distinct()
            .order_by("name")
            .values_list("slug", "name")
        )
        self.fields["insurance"].choices = [("", "Any plan")] + list(
            InsurancePlan.objects.filter(is_active=True, providers__in=active_providers)
            .distinct()
            .order_by("name")
            .values_list("code", "name")
        )
        languages = sorted(
            {
                language.strip()
                for provider_languages in active_providers.values_list("languages", flat=True)
                for language in provider_languages.split(",")
                if language.strip()
            },
            key=str.casefold,
        )
        self.fields["language"].choices = [("", "Any language")] + [
            (language, language) for language in languages
        ]
        self.fields["telehealth"].choices = [
            ("", "Either"),
            ("yes", "Offers video visits"),
            ("no", "Does not offer video visits"),
        ]
        self.fields["accepting_new_patients"].choices = [
            ("", "Either"),
            ("yes", "Accepting new patients"),
            ("no", "Not currently accepting new patients"),
        ]
        for field in self.fields.values():
            field.widget.attrs["class"] = "input"

    def clean(self):
        cleaned_data = super().clean()
        if not any(cleaned_data.get(field) for field in self.fields):
            raise forms.ValidationError("Choose at least one filter to search the public provider directory.")
        return cleaned_data

    def selected_filter_labels(self):
        return {
            self.fields[field].label: dict(self.fields[field].choices)[value]
            for field, value in self.cleaned_data.items()
            if value
        }
