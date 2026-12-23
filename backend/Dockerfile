ARG RUNTIME_IMAGE
FROM ${RUNTIME_IMAGE}
COPY app app
COPY scripts/__init__.py scripts/import_after_sales_refund_items.py scripts/
COPY alembic.ini ./
COPY alembic alembic
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8010"]
