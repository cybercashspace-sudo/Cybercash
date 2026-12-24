from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.models import AppRelease


router = APIRouter(tags=["App download"])
_LOGO_PATH = Path(__file__).resolve().parents[2] / "assets" / "home" / "01_branding" / "cyber_cash_shield_logo.png"
_SITE_URL = "https://www.cybercash.space"


_DOWNLOAD_PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#10251b">
  <meta name="description" content="Explore CYBER CASH, the official Android finance app from Cyber Cash Technologies Ltd. Learn about wallet services, transfers, airtime, data bundles and the latest app download.">
  <meta name="robots" content="index,follow,max-image-preview:large">
  <link rel="canonical" href="https://www.cybercash.space/">
  <link rel="icon" type="image/png" href="/app-download/logo.png">
  <meta property="og:type" content="website">
  <meta property="og:site_name" content="CYBER CASH">
  <meta property="og:title" content="CYBER CASH | Official App and Information">
  <meta property="og:description" content="Get details about CYBER CASH services and download the official Android app.">
  <meta property="og:url" content="https://www.cybercash.space/">
  <meta property="og:image" content="https://www.cybercash.space/app-download/logo.png">
  <meta name="twitter:card" content="summary">
  <meta name="twitter:title" content="CYBER CASH | Official App and Information">
  <meta name="twitter:description" content="Get details about CYBER CASH services and download the official Android app.">
  <meta name="twitter:image" content="https://www.cybercash.space/app-download/logo.png">
  <title>CYBER CASH | Official Android Finance App</title>
  <script type="application/ld+json">
  {
    "@context": "https://schema.org",
    "@graph": [
      {
        "@type": "Organization",
        "@id": "https://www.cybercash.space/#organization",
        "name": "Cyber Cash Technologies Ltd",
        "alternateName": "CYBER CASH",
        "url": "https://www.cybercash.space/",
        "logo": "https://www.cybercash.space/app-download/logo.png"
      },
      {
        "@type": "WebSite",
        "@id": "https://www.cybercash.space/#website",
        "url": "https://www.cybercash.space/",
        "name": "CYBER CASH",
        "publisher": { "@id": "https://www.cybercash.space/#organization" },
        "inLanguage": "en"
      },
      {
        "@type": "SoftwareApplication",
        "@id": "https://www.cybercash.space/#app",
        "name": "CYBER CASH",
        "applicationCategory": "FinanceApplication",
        "operatingSystem": "Android",
        "url": "https://www.cybercash.space/",
        "description": "The official CYBER CASH Android app for wallet services, transfers, airtime, data bundles and other supported financial services.",
        "publisher": { "@id": "https://www.cybercash.space/#organization" },
        "featureList": [
          "Wallet, deposits and withdrawals",
          "Person-to-person transfers",
          "Airtime and data bundle purchases",
          "Cards, investments, loans and escrow services, subject to eligibility and availability"
        ]
      }
    ]
  }
  </script>
  <style>
    :root { color-scheme: dark; --bg:#08120d; --panel:#10251b; --gold:#e9c66d; --text:#f6f4ec; --muted:#b8c3bb; }
    * { box-sizing:border-box; }
    body { margin:0; min-height:100vh; display:grid; place-items:center; padding:24px; background:radial-gradient(ellipse at top,#1a3829 0,#08120d 62%); color:var(--text); font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif; }
    main { width:min(100%,440px); padding:34px 26px; text-align:center; background:rgba(16,37,27,.94); border:1px solid rgba(233,198,109,.22); border-radius:24px; box-shadow:0 22px 70px rgba(0,0,0,.35); }
    .mark { display:block; width:100px; height:74px; object-fit:contain; margin:0 auto 18px; padding:4px; border-radius:14px; border:1px solid rgba(233,198,109,.25); background:#050505; }
    h1 { margin:0; font-size:25px; letter-spacing:.08em; }
    h2 { margin:22px 0 8px; font-size:17px; }
    p { margin:12px 0 22px; color:var(--muted); }
    .features { margin:0 auto 18px; padding:0; list-style:none; color:var(--muted); font-size:14px; }
    .features li { padding:5px 0; }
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
    <p>CYBER CASH is the official Android finance app from Cyber Cash Technologies Ltd.</p>
    <h2>App details</h2>
    <p class="note">Platform: Android<br>Publisher: Cyber Cash Technologies Ltd<br>Category: Finance</p>
    <h2>Available app features</h2>
    <ul class="features">
      <li>Wallet, deposits and withdrawals</li>
      <li>Person-to-person transfers</li>
      <li>Airtime and data bundles</li>
      <li>Cards, investments, loans and escrow services</li>
    </ul>
    <p class="note">Features may depend on account eligibility and service availability.</p>
    <div id="version" class="version" role="status">Checking for the latest app...</div>
    <a id="download" class="button" href="#" aria-disabled="true">Loading download...</a>
    <p id="note" class="note">Use only the official CYBER CASH app. Service availability and eligibility may vary.</p>
  </main>
  <script>
    (async function () {
      const button = document.getElementById("download");
      const version = document.getElementById("version");
      const note = document.getElementById("note");
      try {
        const response = await fetch("/app-download/latest?refresh=" + Date.now(), { cache: "no-store", headers: { "Accept": "application/json" } });
        if (!response.ok) throw new Error("unavailable");
        const release = await response.json();
        const url = new URL(String(release.download_url || ""), window.location.origin);
        if (!release.available || url.protocol !== "https:" || !release.download_url) throw new Error("not-ready");
        button.href = url.href;
        button.target = "_blank";
        button.rel = "noopener noreferrer";
        button.textContent = "Download APK";
        button.setAttribute("aria-disabled", "false");
        const rawVersion = String(release.version || "").trim();
        const safeVersion = /^[A-Za-z0-9][A-Za-z0-9.+_-]{0,31}$/.test(rawVersion)
          ? rawVersion
          : "";
        version.textContent = safeVersion ? "Latest version " + safeVersion : "Latest Android version";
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
    return HTMLResponse(
        _DOWNLOAD_PAGE,
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@router.get("/robots.txt", include_in_schema=False)
async def robots_txt():
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /app-download/latest\n"
        "Disallow: /health\n"
        "Disallow: /docs\n"
        "Disallow: /openapi.json\n"
        f"Sitemap: {_SITE_URL}/sitemap.xml\n"
    )
    return PlainTextResponse(body, headers={"Cache-Control": "public, max-age=3600"})


@router.get("/sitemap.xml", include_in_schema=False)
async def sitemap_xml():
    # The site root is canonical; /download is intentionally omitted because it
    # serves the same page and would create duplicate search results.
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{_SITE_URL}/</loc></url>"
        "</urlset>"
    )
    return Response(
        content=body,
        media_type="application/xml",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/app-download/latest")
async def latest_app_download(response: Response, db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    try:
        result = await db.execute(
            select(AppRelease).where(AppRelease.id == 1, AppRelease.is_active.is_(True))
        )
        release = result.scalar_one_or_none()
        return {
            "available": bool(release and release.apk_url),
            "download_url": release.apk_url if release else "",
            "version": release.version if release else "",
            "updated_at": release.updated_at.isoformat() if release and release.updated_at else None,
        }
    finally:
        await db.close()

