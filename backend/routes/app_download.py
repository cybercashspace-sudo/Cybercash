from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.models.app_download import AppDownloadRelease


router = APIRouter(tags=["App download"])
_LOGO_PATH = Path(__file__).resolve().parents[2] / "assets" / "home" / "01_branding" / "cyber_cash_shield_logo.png"


_DOWNLOAD_PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#10251b">
  <link rel="icon" type="image/png" href="/app-download/logo.png">
  <title>Download CYBER CASH</title>
  <style>
    :root { color-scheme: dark; --bg:#08120d; --panel:#10251b; --gold:#e9c66d; --text:#f6f4ec; --muted:#b8c3bb; }
    * { box-sizing:border-box; }
    body { margin:0; min-height:100vh; display:grid; place-items:center; padding:24px; background:radial-gradient(ellipse at top,#1a3829 0,#08120d 62%); color:var(--text); font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif; }
    main { width:min(100%,440px); padding:34px 26px; text-align:center; background:rgba(16,37,27,.94); border:1px solid rgba(233,198,109,.22); border-radius:24px; box-shadow:0 22px 70px rgba(0,0,0,.35); }
    .mark { display:block; width:100px; height:74px; object-fit:contain; margin:0 auto 18px; padding:4px; border-radius:14px; border:1px solid rgba(233,198,109,.25); background:#050505; }
    h1 { margin:0; font-size:25px; letter-spacing:.08em; }
    p { margin:12px 0 22px; color:var(--muted); }
    .version { min-height:22px; margin:-8px 0 18px; color:var(--gold); font-size:14px; }
    a.button { display:block; padding:14px 18px; border-radius:14px; background:var(--gold); color:#10251b; font-weight:800; text-decoration:none; }
    a.button[aria-disabled="true"] { opacity:.55; pointer-events:none; }
    .note { margin:16px 0 0; font-size:12px; color:var(--muted); }
  </style>
</head>
<body>
  <main>
    <img class="mark" src="/app-download/logo.png" alt="CYBER CASH shield logo">
    <h1>CYBER CASH</h1>
    <p>Download the official Android app and manage your money securely.</p>
    <div id="version" class="version" role="status">Checking for the latest app…</div>
    <a id="download" class="button" href="#" aria-disabled="true">Loading download…</a>
    <p id="note" class="note">Use only the official CYBER CASH app.</p>
  </main>
  <script>
    (async function () {
      const button = document.getElementById("download");
      const version = document.getElementById("version");
      const note = document.getElementById("note");
      try {
        const response = await fetch("/app-download/latest", { cache: "no-store", headers: { "Accept": "application/json" } });
        if (!response.ok) throw new Error("unavailable");
        const release = await response.json();
        const url = new URL(String(release.download_url || ""), window.location.origin);
        if (!release.available || url.protocol !== "https:" || !release.download_url) throw new Error("not-ready");
        button.href = url.href;
        button.target = "_blank";
        button.rel = "noopener noreferrer";
        button.textContent = "Download APK";
        button.setAttribute("aria-disabled", "false");
        version.textContent = release.version ? "Latest version " + release.version : "Latest Android version";
        note.textContent = "If prompted, allow your browser to install apps from this source.";
      } catch (_) {
        version.textContent = "";
        button.textContent = "Download not available yet";
        note.textContent = "Please check back later.";
      }
    })();
  </script>
</body>
</html>"""


@router.get("/app-download/logo.png", include_in_schema=False)
async def app_download_logo():
    return FileResponse(
        _LOGO_PATH,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.get("/download", response_class=HTMLResponse, include_in_schema=False)
async def app_download_page():
    return HTMLResponse(_DOWNLOAD_PAGE)


@router.get("/app-download/latest")
async def latest_app_download(db: AsyncSession = Depends(get_db)):
    try:
        result = await db.execute(select(AppDownloadRelease).filter(AppDownloadRelease.id == 1))
        release = result.scalars().first()
        return {
            "available": bool(release and release.download_url),
            "download_url": release.download_url if release else "",
            "version": release.version if release else "",
            "updated_at": release.updated_at.isoformat() if release and release.updated_at else None,
        }
    finally:
        await db.close()
