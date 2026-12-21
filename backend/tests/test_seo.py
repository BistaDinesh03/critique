from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import uuid
import xml.etree.ElementTree as ET

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event

from app.config import settings
from app.database import SessionLocal, engine
from app.main import app
from app.models import Project, Question, Response as FeedbackResponse, User

client = TestClient(app)

# These assertions are written against the production origin. The SEO routes
# now build their absolute URLs from settings.APP_URL, so pin it here rather
# than depending on whatever the test environment happens to be configured
# with (the sitemap rows below would otherwise assert against the wrong host).
PRODUCTION_ORIGIN = "https://critique.page"


@pytest.fixture(autouse=True)
def configured_origin(monkeypatch):
    monkeypatch.setattr(settings, "APP_URL", PRODUCTION_ORIGIN)


def test_robots_txt_returns_200():
    response = client.get("/robots.txt")
    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]


def test_robots_txt_references_sitemap():
    response = client.get("/robots.txt")
    assert "Sitemap: https://critique.page/sitemap.xml" in response.text


def test_robots_txt_disallows_private_areas():
    response = client.get("/robots.txt")
    text = response.text
    assert "Disallow: /my-projects" in text
    assert "Disallow: /api/" in text
    assert "Disallow: /auth/" in text


def test_sitemap_returns_200():
    response = client.get("/sitemap.xml")
    assert response.status_code == 200
    assert "xml" in response.headers["content-type"]


def test_sitemap_contains_homepage():
    response = client.get("/sitemap.xml")
    assert "https://critique.page/" in response.text


def test_sitemap_contains_discover():
    response = client.get("/sitemap.xml")
    assert "https://critique.page/discover" in response.text


def test_sitemap_is_valid_xml():
    import xml.etree.ElementTree as ET
    response = client.get("/sitemap.xml")
    root = ET.fromstring(response.text)
    assert root.tag.endswith("urlset")


def test_sitemap_does_not_include_private_pages():
    response = client.get("/sitemap.xml")
    text = response.text
    assert "/my-projects" not in text
    assert "/api/" not in text
    assert "/auth/" not in text


def test_og_image_webp_and_png_assets_served():
    """Ensure both optimized og-image.webp and fallback og-image.png are served."""
    res_webp = client.get("/static/og-image.webp")
    assert res_webp.status_code == 200
    assert "webp" in res_webp.headers.get("content-type", "")

    res_png = client.get("/static/og-image.png")
    assert res_png.status_code == 200
    assert "png" in res_png.headers.get("content-type", "")


def test_homepage_declares_webp_og_and_twitter_image():
    """Ensure index.html includes WebP for modern social crawlers."""
    res = client.get("/")
    assert res.status_code == 200
    assert '<meta property="og:image" content="https://critique.page/static/og-image.webp">' in res.text
    assert '<meta property="og:image:type" content="image/webp">' in res.text
    assert '<meta name="twitter:image" content="https://critique.page/static/og-image.webp">' in res.text


def test_social_image_dimensions_and_alt_attributes():
    """Ensure og:image dimensions, og:image:alt, and twitter:image:alt are present on pages."""
    res = client.get("/")
    assert res.status_code == 200
    assert '<meta property="og:image:width" content="1200">' in res.text
    assert '<meta property="og:image:height" content="630">' in res.text
    assert '<meta property="og:image:alt" content="Critique — Ask one question. Get real answers.">' in res.text
    assert '<meta name="twitter:image:alt" content="Critique — Ask one question. Get real answers.">' in res.text

    # Also verify project detail template has the tags
    frontend_dir = Path(__file__).resolve().parent.parent.parent / "frontend"
    html = (frontend_dir / "project_detail.html").read_text(encoding="utf-8")
    assert '<meta property="og:image:width" content="1200">' in html
    assert '<meta property="og:image:height" content="630">' in html
    assert '<meta property="og:image:alt" content="Critique — Ask one question. Get real answers.">' in html
    assert '<meta name="twitter:image:alt" content="Critique — Ask one question. Get real answers.">' in html


def test_homepage_has_application_and_organization_structured_data():
    response = client.get("/")
    assert response.status_code == 200
    head = re.search(r"<head>(.*?)</head>", response.text, re.DOTALL).group(1)
    blocks = re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', head, re.DOTALL
    )
    assert len(blocks) == 1
    data = json.loads(blocks[0])
    assert data["@context"] == "https://schema.org"
    entities = {entity["@type"]: entity for entity in data["@graph"]}
    assert set(entities) == {"SoftwareApplication", "Organization"}
    application = entities["SoftwareApplication"]
    organization = entities["Organization"]
    assert application["name"] == organization["name"] == "Critique"
    assert application["url"] == organization["url"] == f"{PRODUCTION_ORIGIN}/"
    assert application["@id"] != organization["@id"]
    assert application["publisher"] == {"@id": organization["@id"]}
    assert application["description"]


def test_feed_xml_returns_200():
    response = client.get("/feed.xml")
    assert response.status_code == 200
    assert "application/rss+xml" in response.headers["content-type"]


def test_feed_xml_is_valid_rss():
    response = client.get("/feed.xml")
    root = ET.fromstring(response.text)
    assert root.tag == "rss"
    assert root.attrib.get("version") == "2.0"
    assert "xmlns:" not in response.text
    channel = root.find("channel")
    assert channel is not None
    assert channel.find("title") is not None
    assert channel.find("link") is not None
    assert channel.find("link").text == "https://critique.page/discover"


def test_feed_xml_includes_active_question_counts_escaping_and_no_private_data():
    unique = uuid.uuid4().hex[:8]
    owner_email = f"private-{unique}@example.com"
    secret_suggestion = f"SUPER-SECRET-SUGGESTION-{unique}"
    visitor_ip_hash = f"iphash-{unique}"
    now = datetime.now(timezone.utc)

    created_user_id = None
    created_project_ids = []
    try:
        with SessionLocal() as db:
            owner = User(
                github_id=int(uuid.uuid4().int % 100000000),
                username=f"feed-owner-{unique}",
                email=owner_email,
            )
            db.add(owner)
            db.flush()
            created_user_id = owner.id

            # 0 responses, no active question
            p_zero = Project(
                title=f"Zero {unique}",
                description="Project with no active question.",
                owner_id=owner.id,
                created_at=now + timedelta(seconds=1),
            )
            # 1 response, multiple questions (newest active must win; inactive ignored)
            p_one = Project(
                title=f"One {unique}",
                description="Project with one response.",
                owner_id=owner.id,
                created_at=now + timedelta(seconds=2),
            )
            # Many responses, hostile XML/HTML characters in title, description, question
            p_many = Project(
                title=f'Many & <tag> "{unique}" \'test\'',
                description='Desc with <b>html</b> & "quotes" \'apos\'',
                owner_id=owner.id,
                created_at=now + timedelta(seconds=3),
            )
            db.add_all([p_zero, p_one, p_many])
            db.flush()
            created_project_ids = [p_zero.id, p_one.id, p_many.id]

            # Inactive question on p_zero must not be shown
            db.add(
                Question(
                    project_id=p_zero.id,
                    text="Inactive question should not appear",
                    is_active=False,
                    created_at=now,
                )
            )

            # Questions on p_one
            q_one_old = Question(
                project_id=p_one.id,
                text="Older active question",
                is_active=True,
                created_at=now - timedelta(hours=2),
            )
            q_one_new = Question(
                project_id=p_one.id,
                text="Newest active question",
                is_active=True,
                created_at=now - timedelta(hours=1),
            )
            q_one_inactive = Question(
                project_id=p_one.id,
                text="Even newer inactive question",
                is_active=False,
                created_at=now,
            )
            db.add_all([q_one_old, q_one_new, q_one_inactive])
            db.flush()

            db.add(
                FeedbackResponse(
                    question_id=q_one_new.id,
                    clarity="clear",
                    would_use="yes",
                    suggestion=secret_suggestion,
                    ip_hash=visitor_ip_hash,
                )
            )

            # Questions & responses on p_many (count spans all questions on project)
            q_many_old = Question(
                project_id=p_many.id,
                text="Old question on many",
                is_active=True,
                created_at=now - timedelta(hours=2),
            )
            q_many_new = Question(
                project_id=p_many.id,
                text='What about <script> & "this" \'quote\'?',
                is_active=True,
                created_at=now - timedelta(hours=1),
            )
            db.add_all([q_many_old, q_many_new])
            db.flush()

            db.add_all(
                [
                    FeedbackResponse(
                        question_id=q_many_old.id,
                        clarity="clear",
                        would_use="yes",
                        suggestion=secret_suggestion,
                        ip_hash=visitor_ip_hash,
                    ),
                    FeedbackResponse(
                        question_id=q_many_new.id,
                        clarity="mixed",
                        would_use="maybe",
                        suggestion=secret_suggestion,
                        ip_hash=visitor_ip_hash,
                    ),
                ]
            )
            db.commit()

        queries = []

        def _count_query(conn, cursor, statement, parameters, context, executemany):
            queries.append(statement)

        event.listen(engine, "before_cursor_execute", _count_query)
        try:
            response = client.get("/feed.xml")
        finally:
            event.remove(engine, "before_cursor_execute", _count_query)

        assert response.status_code == 200
        assert "application/rss+xml" in response.headers["content-type"]
        assert len(queries) == 1, f"Expected a single SQL query (no N+1), got {len(queries)}"
        assert "xmlns:" not in response.text
        assert secret_suggestion not in response.text
        assert owner_email not in response.text
        assert visitor_ip_hash not in response.text

        root = ET.fromstring(response.text)
        assert root.tag == "rss"
        assert root.attrib.get("version") == "2.0"

        items_by_link = {}
        for item in root.findall("./channel/item"):
            link = item.find("link").text
            guid = item.find("guid")
            assert guid is not None
            assert guid.attrib.get("isPermaLink") == "true"
            assert guid.text == link
            items_by_link[link] = item

        item_zero = items_by_link[f"{PRODUCTION_ORIGIN}/project/{created_project_ids[0]}"]
        desc_zero = item_zero.find("description").text
        assert "Project with no active question." in desc_zero
        assert "Question:" not in desc_zero
        assert "Inactive question should not appear" not in desc_zero
        assert "No responses yet - be the first to give feedback." in desc_zero

        item_one = items_by_link[f"{PRODUCTION_ORIGIN}/project/{created_project_ids[1]}"]
        desc_one = item_one.find("description").text
        assert "Project with one response." in desc_one
        assert "Question: Newest active question" in desc_one
        assert "Older active question" not in desc_one
        assert "Even newer inactive question" not in desc_one
        assert "1 response so far." in desc_one

        item_many = items_by_link[f"{PRODUCTION_ORIGIN}/project/{created_project_ids[2]}"]
        assert item_many.find("title").text == f'Many & <tag> "{unique}" \'test\''
        desc_many = item_many.find("description").text
        assert 'Desc with <b>html</b> & "quotes" \'apos\'' in desc_many
        assert 'Question: What about <script> & "this" \'quote\'?' in desc_many
        assert "2 responses so far." in desc_many
    finally:
        with SessionLocal() as db:
            for pid in created_project_ids:
                project = db.query(Project).filter(Project.id == pid).first()
                if project is not None:
                    db.delete(project)
            if created_user_id is not None:
                user = db.query(User).filter(User.id == created_user_id).first()
                if user is not None:
                    db.delete(user)
            db.commit()


def test_apple_touch_icon_and_mask_icon_on_all_pages():
    """Ensure apple-touch-icon and mask-icon tags are declared across all HTML pages."""
    frontend_dir = Path(__file__).resolve().parent.parent.parent / "frontend"
    html_files = list(frontend_dir.glob("*.html"))
    assert len(html_files) >= 6

    for html_file in html_files:
        content = html_file.read_text(encoding="utf-8")
        assert '<link rel="apple-touch-icon" href="/static/logo.png">' in content, f"Missing apple-touch-icon in {html_file.name}"
        assert '<link rel="mask-icon" href="/static/favicon.svg" color="#2563eb">' in content, f"Missing mask-icon in {html_file.name}"

    # Verify assets resolve without 404
    res_apple = client.get("/static/logo.png")
    assert res_apple.status_code == 200
    res_mask = client.get("/static/favicon.svg")
    assert res_mask.status_code == 200


def test_my_projects_declares_twitter_card_metadata():
    """my_projects.html carries Twitter Card metadata tags."""
    frontend_dir = Path(__file__).resolve().parent.parent.parent / "frontend"
    html = (frontend_dir / "my_projects.html").read_text(encoding="utf-8")
    assert '<meta name="twitter:card" content="summary">' in html
    assert '<meta name="twitter:title" content="My Projects — Critique">' in html
    assert '<meta name="twitter:description"' in html

RSS_LINK_RE = re.compile(
    r'<link\s+rel="alternate"\s+type="application/rss\+xml"\s+title="[^"]*"\s+href="/feed\.xml"\s*>'
)

def test_every_frontend_html_page_has_one_rss_autodiscovery_link():
    """Any .html added under frontend/ must advertise the feed exactly once."""
    frontend_dir = Path(__file__).resolve().parent.parent.parent / "frontend"
    html_files = list(frontend_dir.rglob("*.html"))
    assert len(html_files) >= 6
    for html_file in html_files:
        content = html_file.read_text(encoding="utf-8")
        assert len(RSS_LINK_RE.findall(content)) == 1, f"Expected one RSS autodiscovery link in {html_file.name}"
        assert content.count("application/rss+xml") == 1, f"Unexpected extra RSS link in {html_file.name}"

@pytest.mark.parametrize("path", ["/", "/discover", "/my-projects"])
def test_served_pages_include_rss_autodiscovery_link(path):
    response = client.get(path)
    assert response.status_code == 200
    assert len(RSS_LINK_RE.findall(response.text)) == 1

def test_unknown_route_404_page_includes_rss_autodiscovery_link():
    response = client.get("/definitely-not-a-page", headers={"accept": "text/html"})
    assert response.status_code == 404
    assert len(RSS_LINK_RE.findall(response.text)) == 1
