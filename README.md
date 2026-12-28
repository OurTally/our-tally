# our-tally

An independent, crowd-checked tally of the public results forms from Kenya's elections. **Not official**, and not linked to IEBC, any party or any media house.

Early work: nothing here is ready to rely on yet.

```
cp .env.example .env      # add an OpenRouter key
docker compose up -d      # Postgres, S3 storage, API and workers
```

The API is then on http://127.0.0.1:58000. Start with [CONTRACT.md](CONTRACT.md) and [db/schema.sql](db/schema.sql).
