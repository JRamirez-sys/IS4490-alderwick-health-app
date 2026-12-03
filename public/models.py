from django.db import models


class PublicAISummaryCache(models.Model):
    class SummaryType(models.TextChoices):
        POLICY = "policy", "Public policy"
        INSURANCE = "insurance", "Insurance matrix"

    summary_type = models.CharField(max_length=20, choices=SummaryType.choices)
    resource_key = models.CharField(max_length=180)
    cache_key = models.CharField(max_length=64, unique=True)
    model_name = models.CharField(max_length=120)
    summary = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["summary_type", "resource_key"]),
        ]
        verbose_name = "public AI summary cache entry"
        verbose_name_plural = "public AI summary cache entries"

    def __str__(self):
        return f"{self.get_summary_type_display()} summary cache ({self.resource_key})"


class PublicAISummaryCacheEvent(models.Model):
    class EventType(models.TextChoices):
        HIT = "hit", "Cache hit"
        MISS = "miss", "Cache miss"
        INVALIDATED = "invalidated", "Stale cache entry discarded"

    summary_type = models.CharField(
        max_length=20,
        choices=PublicAISummaryCache.SummaryType.choices,
    )
    event_type = models.CharField(max_length=16, choices=EventType.choices)
    amount = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["summary_type", "event_type", "created_at"]),
        ]
        verbose_name = "public AI summary cache event"
        verbose_name_plural = "public AI summary cache events"

    def __str__(self):
        return f"{self.get_event_type_display()} ({self.get_summary_type_display()})"
