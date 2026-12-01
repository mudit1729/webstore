web: FLASK_ENV=production flask db upgrade && flask init-db && flask seed-demo && uvicorn app.asgi:app --host 0.0.0.0 --port $PORT --workers 2 --proxy-headers --forwarded-allow-ips='*'
worker: FLASK_ENV=production rq worker ai-generation --with-scheduler --url $REDIS_URL
