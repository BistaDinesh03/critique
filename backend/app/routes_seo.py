import html
from datetime import date
from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy import func
from sqlalchemy.orm import Session
from app.config import settings
from app.database import get_db
from app.models import Project, Question, Response as FeedbackResponse
from app.routes_projects import _latest_active_question_subquery

router = APIRouter(tags=["seo"])

# Used when APP_URL is unset or blank. An absolute origin is not optional
# here: a root-relative <loc> cannot be resolved by a crawler, and the
# robots.txt "Sitemap:" line is specified as an absolute URL.
DEFAULT_APP_URL = "http://127.0.0.1:8000"


def site_url() -> str:
    """Return the configured public origin, without a trailing slash.

    These two endpoints are the only place the app emits absolute URLs to
    third parties (crawlers), so they take the origin from configuration the
    same way app/email.py builds magic links -- a self-hosted or staging
    deployment then advertises itself instead of the production domain.

    The value is read per request rather than at import time so it tracks
    configuration (and test overrides) instead of being frozen on first
    import.
    """
    return (settings.APP_URL or "").strip().rstrip("/") or DEFAULT_APP_URL


@router.get("/robots.txt", response_class=Response)
def robots_txt():
    content = "User-agent: *\n"
    content += "Allow: /\n"
    content += "Disallow: /my-projects\n"
    content += "Disallow: /api/\n"
    content += "Disallow: /auth/\n"
    content += "Disallow: /health\n"
    content += "Disallow: /google8ffd0ae5f931d1e6.html\n"
    content += "Disallow: /docs\n"
    content += "Disallow: /redoc\n"
    content += "\n"
    content += "Sitemap: " + site_url() + "/sitemap.xml\n"
    return Response(content=content, media_type="text/plain")


@router.get("/sitemap.xml", response_class=Response)
def sitemap_xml(db: Session = Depends(get_db)):
    projects = db.query(Project.id, Project.created_at).order_by(Project.created_at.desc()).all()

    today = date.today().isoformat()
    urls = []
    urls.append("  <url>\n    <loc>" + site_url() + "/</loc>\n    <lastmod>" + today + "</lastmod>\n    <changefreq>daily</changefreq>\n    <priority>1.0</priority>\n  </url>")
    urls.append("  <url>\n    <loc>" + site_url() + "/discover</loc>\n    <lastmod>" + today + "</lastmod>\n    <changefreq>daily</changefreq>\n    <priority>0.9</priority>\n  </url>")
    urls.append("  <url>\n    <loc>" + site_url() + "/privacy</loc>\n    <lastmod>" + today + "</lastmod>\n    <changefreq>monthly</changefreq>\n    <priority>0.3</priority>\n  </url>")

    for project_id, created_at in projects:
        lastmod = created_at.date().isoformat() if created_at else today
        urls.append("  <url>\n    <loc>" + site_url() + "/project/" + str(project_id) + "</loc>\n    <lastmod>" + lastmod + "</lastmod>\n    <changefreq>weekly</changefreq>\n    <priority>0.7</priority>\n  </url>")

    body = "\n".join(urls)
    xml = '<?xml version="1.0" encoding="UTF-8"?>\n'
    xml += '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
    xml += body + "\n"
    xml += "</urlset>\n"
    return Response(content=xml, media_type="application/xml")


def _response_count_text(response_count: int) -> str:
    if response_count == 0:
        return "No responses yet - be the first to give feedback."
    if response_count == 1:
        return "1 response so far."
    return f"{response_count} responses so far."


@router.get("/feed.xml", response_class=Response)
def rss_feed(db: Session = Depends(get_db)):
    question_subq = _latest_active_question_subquery(db)
    response_count_subq = (
        db.query(
            Question.project_id,
            func.count(FeedbackResponse.id).label("response_count"),
        )
        .join(FeedbackResponse, FeedbackResponse.question_id == Question.id)
        .group_by(Question.project_id)
        .subquery()
    )

    rows = (
        db.query(
            Project,
            question_subq.c.question_text,
            func.coalesce(response_count_subq.c.response_count, 0).label("response_count"),
        )
        .outerjoin(question_subq, question_subq.c.project_id == Project.id)
        .outerjoin(response_count_subq, response_count_subq.c.project_id == Project.id)
        .order_by(Project.created_at.desc())
        .limit(50)
        .all()
    )

    origin = site_url()
    items = []
    for p, question_text, response_count in rows:
        title = html.escape(p.title, quote=True)
        link = f"{origin}/project/{p.id}"
        desc_parts = []
        if p.description:
            desc_parts.append(p.description)
        if question_text:
            desc_parts.append(f"Question: {question_text}")
        desc_parts.append(_response_count_text(int(response_count or 0)))
        desc = html.escape("\n".join(desc_parts), quote=True)
        pub_date = p.created_at.strftime("%a, %d %b %Y %H:%M:%S GMT") if p.created_at else ""
        items.append(
            f"    <item>\n"
            f"      <title>{title}</title>\n"
            f"      <link>{link}</link>\n"
            f"      <guid isPermaLink=\"true\">{link}</guid>\n"
            f"      <description>{desc}</description>\n"
            f"      <pubDate>{pub_date}</pubDate>\n"
            f"    </item>"
        )

    items_xml = "\n".join(items)
    if items_xml:
        items_xml = "\n" + items_xml

    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0">\n'
        '  <channel>\n'
        f'    <title>{html.escape(settings.APP_NAME, quote=True)}</title>\n'
        f'    <link>{origin}/discover</link>\n'
        f'    <description>New projects waiting for feedback on {html.escape(settings.APP_NAME, quote=True)}</description>\n'
        f'    <language>en</language>{items_xml}\n'
        '  </channel>\n'
        '</rss>\n'
    )
    return Response(content=xml, media_type="application/rss+xml")
