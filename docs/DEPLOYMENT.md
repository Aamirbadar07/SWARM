# Deployment boundaries

[Public workshop service](https://swarm-763513914444.asia-south1.run.app/) · [Offline fallback](../README.md#run-locally)

The workshop demo runs one public platform and three private UCP sandbox merchant services on Cloud Run. The platform serves the Next.js export and the FastAPI endpoints. Firestore retains session and checkout state. Deployment access and cloud credentials are not required for local evaluation.

## Container smoke test

The [Dockerfile](../infrastructure/Dockerfile) builds the frontend and installs Python dependencies. The example below uses a disposable SQLite database. It starts the basic planner only.

```sh
docker build -f infrastructure/Dockerfile -t swarm-local .
docker run --rm -p 127.0.0.1:8080:8080 -e APP_ORIGIN=http://127.0.0.1:8080 -e DATABASE_URL=sqlite:////tmp/swarm.db swarm-local
```

Check [health](http://127.0.0.1:8080/api/health). For a complete local checkout use the multi-process launcher in the README.

## Hosted configuration

- The [Cloud Build definition](../cloudbuild.yaml) builds and checks the container. Publishing source on GitHub does not deploy Cloud Run.
- For a durable hosted deployment, configure the correct HTTPS origin and a persistent store. The demo uses Firestore, a dedicated service identity for runtime access and private merchant invocation. See [startup validation](../start.py) and [UCP configuration](../backend/ucp_api.py).
- Keep provider secrets outside source control. Configure optional Vertex AI and the Shopify profile only in environments with appropriate project access and usage limits. The application model meter covers model use only.
- Keep real payments disabled. The anonymous sandbox works without Razorpay. Operator demonstrations use test credentials and server-side authorisation.
- Use a zero-traffic candidate and verify both discovery orders before promotion. Check the canonical URL afterward. Record the previous serving revision for rollback.

The workshop URL depends on the lifetime of the project. [Local checks](TESTING.md) remain reproducible independently of that account.
