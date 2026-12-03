from django.db.models import Q, Sum

from .models import PublicAISummaryCache, PublicAISummaryCacheEvent


def record_public_summary_cache_event(summary_type, event_type, *, amount=1):
    PublicAISummaryCacheEvent.objects.create(
        summary_type=summary_type,
        event_type=event_type,
        amount=amount,
    )


def get_public_summary_cache_analytics(start, end):
    events = PublicAISummaryCacheEvent.objects.filter(
        created_at__gte=start,
        created_at__lt=end,
    )
    aggregate = events.aggregate(
        hits=Sum("amount", filter=Q(event_type=PublicAISummaryCacheEvent.EventType.HIT)),
        misses=Sum("amount", filter=Q(event_type=PublicAISummaryCacheEvent.EventType.MISS)),
        invalidations=Sum(
            "amount",
            filter=Q(event_type=PublicAISummaryCacheEvent.EventType.INVALIDATED),
        ),
    )
    hits = aggregate["hits"] or 0
    misses = aggregate["misses"] or 0
    requests = hits + misses

    by_type = []
    for row in events.values("summary_type").annotate(
        hits=Sum("amount", filter=Q(event_type=PublicAISummaryCacheEvent.EventType.HIT)),
        misses=Sum("amount", filter=Q(event_type=PublicAISummaryCacheEvent.EventType.MISS)),
        invalidations=Sum(
            "amount",
            filter=Q(event_type=PublicAISummaryCacheEvent.EventType.INVALIDATED),
        ),
    ).order_by("summary_type"):
        type_hits = row["hits"] or 0
        type_misses = row["misses"] or 0
        type_requests = type_hits + type_misses
        by_type.append(
            {
                "summary_type": row["summary_type"],
                "label": dict(PublicAISummaryCache.SummaryType.choices).get(
                    row["summary_type"],
                    row["summary_type"],
                ),
                "hits": type_hits,
                "misses": type_misses,
                "requests": type_requests,
                "invalidations": row["invalidations"] or 0,
                "hit_rate": round(type_hits * 100 / type_requests, 1) if type_requests else None,
            }
        )

    return {
        "hits": hits,
        "misses": misses,
        "requests": requests,
        "invalidations": aggregate["invalidations"] or 0,
        "hit_rate": round(hits * 100 / requests, 1) if requests else None,
        "by_type": by_type,
    }
