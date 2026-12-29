# Deploying the live demo on Render (about 5 minutes)

The repo includes a `render.yaml` Blueprint, so Render reads the build and start commands from it.
You only need to log in and paste the keys.

1. Go to **https://dashboard.render.com** and sign in with GitHub. If Render asks for access to
   repositories, allow it for `preksha2166/langgraph-resilient-agents` (or all repositories).
2. Click **New +** (top right) → **Blueprint**.
3. Pick the repo **langgraph-resilient-agents** → **Connect**.
4. Render shows the `resilient-agents` web service from `render.yaml` and asks for the secret values:
   - `GROQ_API_KEY`: the `gsk_...` value from your local `.env`
   - `TAVILY_API_KEY`: the `tvly-...` value from your local `.env`
   - `LANGSMITH_API_KEY`: leave it empty for now, or paste a working key (the app disables tracing by itself if the key is rejected)
5. Click **Apply**. The first build takes 3–5 minutes. When the service shows **Live**, open its URL
   (something like `https://resilient-agents-xxxx.onrender.com`).
6. Check `https://<your-url>/api/health`: it should say `"groq": true, "tavily": true`.

Notes
- The free plan sleeps after 15 minutes without traffic. The first visit after that takes about 30–60 seconds to wake up.
- Guardrails from `render.yaml`: 8 live runs per IP per hour and 2 concurrent runs. Simulated mode is unlimited.
- Checkpoints are stored in `/tmp` on the free plan, so they survive a crash in the app but not a redeploy.
- Afterwards, add the URL to the GitHub repo's **About → Website** field and to the top of the README.
