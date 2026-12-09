# Runtime entry points and backend connection

This branch ships one Android client and one live API service.

- Android starts at `main.py`, which runs `kivy_app.CyberCashApp`.
- Render serves the API from `backend.main:app`; both Render's service command and the Procfile point to this same ASGI app.
- The Kivy code uses the shared `api.client.api_client`. Compatibility wrappers (such as `services.api`) delegate to that client and do not create another service connection.
- The single packaged API origin is `https://www.cybercash.space`. The optional local/deployment override is `CYBERCASH_API_URL`; the Android build workflows set that same origin.
- Backend credentials and database URLs belong only in the backend's private environment. The public API origin is not a credential.

Do not add a second Render web service or alternate Kivy API URL for this application. For a deliberate backend migration, change the canonical API origin in `app_config.json` and the two Android workflows together, then deploy and verify the same Render service.
