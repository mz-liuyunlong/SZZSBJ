"""Scheduled alert scripts that cannot be expressed in the notification studio.

Only pure decision helpers and read-mostly Celery tasks live here. The
notification studio remains the first-choice surface; this module covers
cross-day/window alerts that need SQL aggregation.
"""
