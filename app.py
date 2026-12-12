"""Vivera Growth backend: public API + admin API + dashboard."""
import os, re, hmac, smtplib, threading, uuid
from datetime import datetime, timezone
from email.message import EmailMessage
from functools import wraps
from dotenv import load_dotenv
from flask import Flask, abort, jsonify, render_template, request, send_from_directory
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_sqlalchemy import SQLAlchemy

load_dotenv()
BASE = os.path.dirname(os.path.abspath(__file__))
UPLOADS = os.path.join(BASE, "uploads")
os.makedirs(UPLOADS, exist_ok=True)

app = Flask(__name__)
db_url = os.getenv("DATABASE_URL") or "sqlite:///" + os.path.join(BASE, "vivera.db")
if db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql://", 1)
app.config.update(SQLALCHEMY_DATABASE_URI=db_url, SQLALCHEMY_TRACK_MODIFICATIONS=False,
                  MAX_CONTENT_LENGTH=6 * 1024 * 1024)
origins = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "*").split(",") if o.strip()]
CORS(app, resources={r"/api/*": {"origins": origins}})
db = SQLAlchemy(app)
limiter = Limiter(get_remote_address, app=app, storage_uri="memory://")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def now():
    return datetime.now(timezone.utc)


class Base(db.Model):
    __abstract__ = True
    id = db.Column(db.Integer, primary_key=True)

    def to_dict(self):
        out = {}
        for c in self.__table__.columns:
            v = getattr(self, c.name)
            out[c.name] = v.isoformat() if isinstance(v, datetime) else v
        return out


class Message(Base):
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(200), nullable=False)
    phone = db.Column(db.String(40))
    service = db.Column(db.String(80))
    message = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime(timezone=True), default=now)
    reply = db.Column(db.Text)  # the last reply you sent from the dashboard
    replied_at = db.Column(db.DateTime(timezone=True))


class Subscriber(Base):
    email = db.Column(db.String(200), unique=True, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=now)
    status = db.Column(db.String(20), default="Subscriber")  # Subscriber / Lead / Customer
    notes = db.Column(db.Text)


class Post(Base):
    slug = db.Column(db.String(160), unique=True, nullable=False)
    title = db.Column(db.String(200), nullable=False)
    category = db.Column(db.String(60), nullable=False)
    excerpt = db.Column(db.String(400), nullable=False)
    body = db.Column(db.Text, nullable=False)
    cover = db.Column(db.String(500))
    author = db.Column(db.String(80), default="Patience Mutisya")
    read_time = db.Column(db.String(20), default="3 min")
    published = db.Column(db.Boolean, default=True)
    published_at = db.Column(db.DateTime(timezone=True), default=now)


class Project(Base):
    title = db.Column(db.String(160), nullable=False)
    category = db.Column(db.String(40), nullable=False)  # Marketing / Creative / Development
    summary = db.Column(db.Text, nullable=False)
    tags = db.Column(db.String(200))
    details = db.Column(db.Text)  # one bullet per line
    link = db.Column(db.String(500))
    cover = db.Column(db.String(500))
    sort = db.Column(db.Integer, default=0)
    published = db.Column(db.Boolean, default=True)


class Team(Base):
    name = db.Column(db.String(120), nullable=False)
    role = db.Column(db.String(120), nullable=False)
    bio = db.Column(db.Text)  # separate paragraphs with a blank line
    photo = db.Column(db.String(500))
    linkedin = db.Column(db.String(500))
    sort = db.Column(db.Integer, default=0)


class Event(Base):
    title = db.Column(db.String(200), nullable=False)
    starts_at = db.Column(db.DateTime(timezone=True), nullable=False)
    location = db.Column(db.String(200))
    description = db.Column(db.Text)
    link = db.Column(db.String(500))
    cover = db.Column(db.String(500))
    published = db.Column(db.Boolean, default=True)


class Service(Base):
    title = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(60), nullable=False)  # which group on the Services page
    icon = db.Column(db.String(40), default="star")  # a Google Material Symbols icon name
    summary = db.Column(db.String(300), nullable=False)  # short text on the card
    description = db.Column(db.Text)  # pop-up: what the service does
    why = db.Column(db.Text)  # pop-up: why your business needs it
    includes = db.Column(db.Text)  # pop-up: one bullet per line
    sort = db.Column(db.Integer, default=0)
    published = db.Column(db.Boolean, default=True)


class Social(Base):
    name = db.Column(db.String(60), nullable=False)  # Instagram, YouTube ...
    url = db.Column(db.String(500), nullable=False)
    sort = db.Column(db.Integer, default=0)


class Setting(db.Model):
    k = db.Column(db.String(60), primary_key=True)
    v = db.Column(db.Text)


RES = {"posts": Post, "projects": Project, "team": Team, "events": Event, "services": Service, "socials": Social}
SETTING_KEYS = ["email", "phone", "whatsapp", "hours", "location"]
OLD_SOCIAL_KEYS = [("instagram", "Instagram"), ("facebook", "Facebook"), ("linkedin", "LinkedIn"), ("tiktok", "TikTok")]
STATUSES = ["Subscriber", "Lead", "Customer"]
DATE_FIELDS = {"published_at", "starts_at"}


def clean(v, n):
    return (v or "").strip()[:n]


def slugify(t):
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")[:150]


def fill(obj, data):
    for c in obj.__table__.columns:
        if c.name in ("id", "slug", "created_at") or c.name not in data:
            continue
        v = data[c.name]
        if c.name in DATE_FIELDS:
            if not v:
                continue
            v = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
            if v.tzinfo is None:
                v = v.replace(tzinfo=timezone.utc)
        elif isinstance(c.type, db.Boolean):
            v = bool(v)
        elif isinstance(c.type, db.Integer):
            v = int(v or 0)
        else:
            v = (str(v) if v is not None else "").strip() if c.name != "body" else str(v or "").strip()
        setattr(obj, c.name, v)


def tidy(res, o):
    """Small clean-ups after saving: make sure social links start with https://."""
    if res == "socials" and o.url and not re.match(r"^https?://", o.url, re.I):
        o.url = "https://" + o.url.lstrip("/")


def notify(subject, body):
    host, user, pwd = os.getenv("SMTP_HOST"), os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD")
    if not (host and user and pwd):
        return

    def run():
        try:
            msg = EmailMessage()
            msg["Subject"], msg["From"], msg["To"] = subject, user, os.getenv("NOTIFY_TO", user)
            msg.set_content(body)
            with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=15) as s:
                s.starttls(); s.login(user, pwd); s.send_message(msg)
        except Exception as exc:
            app.logger.warning("Email alert failed: %s", exc)

    threading.Thread(target=run, daemon=True).start()


def smtp_ready():
    return all(os.getenv(k) for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"))


def send_mail(recipients, subject, body):
    """Send one email to each recipient over one connection. Returns the addresses that failed."""
    host, user, pwd = os.getenv("SMTP_HOST"), os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD")
    subject = " ".join((subject or "").split())[:200] or "Message from Vivera Growth"
    failed = []
    with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=20) as s:
        s.starttls(); s.login(user, pwd)
        for to in recipients:
            try:
                msg = EmailMessage()
                msg["Subject"], msg["From"], msg["To"] = subject, f"Vivera Growth <{user}>", to
                msg.set_content(body)
                s.send_message(msg)
            except Exception as exc:
                app.logger.warning("Could not email %s: %s", to, exc)
                failed.append(to)
    return failed


def mail_error(exc):
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "Gmail refused the login. Check SMTP_USER, and use a Gmail App Password (not your normal password) in SMTP_PASSWORD."
    return f"Could not send the email: {exc}"


NO_SMTP = ("Sending from the dashboard is not set up yet. Use Open in Gmail instead, "
           "or put a Gmail App Password in SMTP_PASSWORD in your .env file and restart.")


def admin_required(fn):
    @wraps(fn)
    def wrapper(*a, **k):
        token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        expected = os.getenv("ADMIN_TOKEN", "")
        if not expected or not hmac.compare_digest(token.encode(), expected.encode()):
            abort(401)
        return fn(*a, **k)
    return wrapper


@app.errorhandler(401)
def _401(_):
    return jsonify(ok=False, error="Unauthorized"), 401


@app.get("/api/health")
def health():
    return jsonify(ok=True)


# ---------------- public ----------------
@app.post("/api/contact")
@limiter.limit("5/minute;30/day")
def contact():
    d = request.get_json(silent=True) or {}
    if d.get("h"):
        return jsonify(ok=True)
    name, email, text = clean(d.get("name"), 120), clean(d.get("email"), 200), clean(d.get("message"), 4000)
    if not name or not text or not EMAIL_RE.match(email):
        return jsonify(ok=False, error="Please provide a name, a valid email and a message."), 400
    m = Message(name=name, email=email, phone=clean(d.get("phone"), 40), service=clean(d.get("service"), 80), message=text)
    db.session.add(m); db.session.commit()
    notify(f"New enquiry from {name} ({m.service or 'no service'})",
           f"Name: {name}\nEmail: {email}\nPhone: {m.phone}\nService: {m.service}\n\n{text}")
    return jsonify(ok=True), 201


@app.post("/api/newsletter")
@limiter.limit("5/minute;20/day")
def newsletter():
    d = request.get_json(silent=True) or {}
    email = clean(d.get("email"), 200).lower()
    if not EMAIL_RE.match(email):
        return jsonify(ok=False, error="Please provide a valid email."), 400
    if not Subscriber.query.filter_by(email=email).first():
        db.session.add(Subscriber(email=email)); db.session.commit()
        notify("New newsletter subscriber", email)
    return jsonify(ok=True), 201


@app.get("/api/posts")
def posts():
    return jsonify([p.to_dict() for p in Post.query.filter_by(published=True).order_by(Post.published_at.desc())])


@app.get("/api/projects")
def projects():
    return jsonify([p.to_dict() for p in Project.query.filter_by(published=True).order_by(Project.sort, Project.id)])


@app.get("/api/team")
def team():
    return jsonify([t.to_dict() for t in Team.query.order_by(Team.sort, Team.id)])


@app.get("/api/events")
def events():
    return jsonify([e.to_dict() for e in Event.query.filter_by(published=True).order_by(Event.starts_at)])


@app.get("/api/services")
def services():
    return jsonify([s.to_dict() for s in Service.query.filter_by(published=True).order_by(Service.sort, Service.id)])


@app.get("/api/socials")
def socials():
    return jsonify([s.to_dict() for s in Social.query.order_by(Social.sort, Social.id)])


@app.get("/api/settings")
def settings():
    return jsonify({s.k: s.v for s in Setting.query.all() if s.k in SETTING_KEYS})


@app.get("/uploads/<path:name>")
def uploads(name):
    return send_from_directory(UPLOADS, name)


# ---------------- admin ----------------
@app.get("/admin")
def admin_page():
    return render_template("admin.html")


@app.get("/api/admin/overview")
@admin_required
def overview():
    return jsonify(messages=Message.query.count(), unread=Message.query.filter_by(is_read=False).count(),
                   subscribers=Subscriber.query.count(), posts=Post.query.count(), projects=Project.query.count(),
                   team=Team.query.count(), events=Event.query.count(), services=Service.query.count())


@app.get("/api/admin/messages")
@admin_required
def a_messages():
    return jsonify([m.to_dict() for m in Message.query.order_by(Message.created_at.desc())])


@app.patch("/api/admin/messages/<int:i>")
@admin_required
def a_msg_read(i):
    m = db.get_or_404(Message, i)
    m.is_read = bool((request.get_json(silent=True) or {}).get("is_read", True))
    db.session.commit()
    return jsonify(ok=True)


@app.delete("/api/admin/messages/<int:i>")
@admin_required
def a_msg_del(i):
    db.session.delete(db.get_or_404(Message, i)); db.session.commit()
    return jsonify(ok=True)


@app.post("/api/admin/messages/<int:i>/reply")
@admin_required
def a_msg_reply(i):
    m = db.get_or_404(Message, i)
    d = request.get_json(silent=True) or {}
    subject, body = clean(d.get("subject"), 200), str(d.get("body") or "").strip()[:8000]
    if not body:
        return jsonify(ok=False, error="Write your reply first."), 400
    if not smtp_ready():
        return jsonify(ok=False, error=NO_SMTP), 503
    try:
        if send_mail([m.email], subject or "Re: your enquiry", body):
            return jsonify(ok=False, error="The email address was refused: " + m.email), 502
    except Exception as exc:
        return jsonify(ok=False, error=mail_error(exc)), 502
    m.reply, m.replied_at, m.is_read = body, now(), True
    db.session.commit()
    return jsonify(ok=True, message="Reply sent ✓")


@app.get("/api/admin/subscribers")
@admin_required
def a_subs():
    return jsonify([s.to_dict() for s in Subscriber.query.order_by(Subscriber.created_at.desc())])


@app.patch("/api/admin/subscribers/<int:i>")
@admin_required
def a_sub_edit(i):
    s = db.get_or_404(Subscriber, i)
    d = request.get_json(silent=True) or {}
    if "status" in d and d["status"] in STATUSES:
        s.status = d["status"]
    if "notes" in d:
        s.notes = clean(d["notes"], 2000)
    db.session.commit()
    return jsonify(ok=True)


@app.post("/api/admin/subscribers/<int:i>/email")
@admin_required
def a_sub_email(i):
    s = db.get_or_404(Subscriber, i)
    d = request.get_json(silent=True) or {}
    subject, body = clean(d.get("subject"), 200), str(d.get("body") or "").strip()[:8000]
    if not body:
        return jsonify(ok=False, error="Write your message first."), 400
    if not smtp_ready():
        return jsonify(ok=False, error=NO_SMTP), 503
    try:
        if send_mail([s.email], subject, body):
            return jsonify(ok=False, error="The email address was refused: " + s.email), 502
    except Exception as exc:
        return jsonify(ok=False, error=mail_error(exc)), 502
    return jsonify(ok=True, message="Email sent ✓")


@app.post("/api/admin/subscribers/email-all")
@admin_required
def a_sub_email_all():
    d = request.get_json(silent=True) or {}
    subject, body = clean(d.get("subject"), 200), str(d.get("body") or "").strip()[:8000]
    if not subject or not body:
        return jsonify(ok=False, error="Add a subject and a message first."), 400
    if not smtp_ready():
        return jsonify(ok=False, error=NO_SMTP), 503
    q = Subscriber.query
    if d.get("status") in STATUSES:
        q = q.filter_by(status=d["status"])
    emails = [s.email for s in q.order_by(Subscriber.id).limit(400)]
    if not emails:
        return jsonify(ok=False, error="There is nobody to send to."), 400
    footer = "\n\n--\nYou are receiving this because you subscribed on our website. To stop, reply with the word unsubscribe."

    def run():
        try:
            bad = send_mail(emails, subject, body + footer)
            app.logger.info("Newsletter sent to %d, failed %d", len(emails) - len(bad), len(bad))
        except Exception as exc:
            app.logger.warning("Newsletter failed: %s", exc)

    threading.Thread(target=run, daemon=True).start()
    return jsonify(ok=True, message=f"Sending to {len(emails)} people now. This can take a minute.")


@app.delete("/api/admin/subscribers/<int:i>")
@admin_required
def a_sub_del(i):
    db.session.delete(db.get_or_404(Subscriber, i)); db.session.commit()
    return jsonify(ok=True)


@app.get("/api/admin/settings")
@admin_required
def a_settings():
    cur = {s.k: s.v for s in Setting.query.all()}
    return jsonify({k: cur.get(k, "") for k in SETTING_KEYS})


@app.put("/api/admin/settings")
@admin_required
def a_settings_put():
    d = request.get_json(silent=True) or {}
    for k in SETTING_KEYS:
        if k in d:
            s = db.session.get(Setting, k) or Setting(k=k)
            s.v = clean(d[k], 500)
            db.session.add(s)
    db.session.commit()
    return jsonify(ok=True)


@app.post("/api/admin/upload")
@admin_required
def a_upload():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify(ok=False, error="No file"), 400
    ext = f.filename.rsplit(".", 1)[-1].lower()
    if ext not in ("jpg", "jpeg", "png", "webp", "gif"):
        return jsonify(ok=False, error="Use a JPG, PNG, WEBP or GIF image."), 400
    if os.getenv("CLOUDINARY_URL"):
        import cloudinary.uploader
        url = cloudinary.uploader.upload(f, folder="vivera")["secure_url"]
    else:
        name = f"{uuid.uuid4().hex}.{ext}"
        f.save(os.path.join(UPLOADS, name))
        url = request.host_url.rstrip("/") + "/uploads/" + name
    return jsonify(ok=True, url=url)


@app.get("/api/admin/<res>")
@admin_required
def a_list(res):
    M = RES.get(res) or abort(404)
    order = {"posts": Post.published_at.desc(), "events": Event.starts_at.desc()}.get(res, M.id.desc())
    return jsonify([r.to_dict() for r in M.query.order_by(order)])


@app.post("/api/admin/<res>")
@admin_required
def a_create(res):
    M = RES.get(res) or abort(404)
    d = request.get_json(silent=True) or {}
    o = M()
    if res == "posts":
        if not all(clean(d.get(k), 3) for k in ("title", "category", "excerpt", "body")):
            return jsonify(ok=False, error="Title, category, excerpt and body are required."), 400
        o.slug = slugify(d["title"])
        if Post.query.filter_by(slug=o.slug).first():
            o.slug += "-" + datetime.now().strftime("%H%M%S")
    if res == "services" and not (clean(d.get("title"), 2) and clean(d.get("summary"), 2)):
        return jsonify(ok=False, error="A service needs a name and a short summary."), 400
    if res == "socials" and not (clean(d.get("name"), 2) and clean(d.get("url"), 4)):
        return jsonify(ok=False, error="Add the platform name and the link."), 400
    fill(o, d)
    tidy(res, o)
    db.session.add(o); db.session.commit()
    return jsonify(ok=True, id=o.id), 201


@app.put("/api/admin/<res>/<int:i>")
@admin_required
def a_update(res, i):
    o = db.get_or_404(RES.get(res) or abort(404), i)
    fill(o, request.get_json(silent=True) or {})
    tidy(res, o)
    db.session.commit()
    return jsonify(ok=True)


@app.delete("/api/admin/<res>/<int:i>")
@admin_required
def a_delete(res, i):
    db.session.delete(db.get_or_404(RES.get(res) or abort(404), i)); db.session.commit()
    return jsonify(ok=True)


SERVICES_SEED = [
 {
  "title": "Email marketing",
  "category": "Digital Marketing",
  "icon": "mail",
  "summary": "Lifecycle flows and campaigns that turn first-time buyers into repeat customers.",
  "description": "We plan, write and send the emails your customers actually open: a welcome series for new subscribers, regular newsletters, and automated follow-ups after a purchase or enquiry.\n\nEvery send is tracked, so we can see which subject lines, offers and timings bring people back.",
  "why": "Email is a channel you own. Nobody can change an algorithm between you and your customer list.\n\nIt is also one of the most affordable ways to turn a one-time buyer into a repeat customer, because you are writing to people who already know you.",
  "includes": [
   "Welcome and follow-up email flows",
   "Monthly or weekly campaigns",
   "List segmentation and clean-up",
   "Monthly open, click and sales report"
  ]
 },
 {
  "title": "SEO",
  "category": "Digital Marketing",
  "icon": "search",
  "summary": "Technical health, content and local visibility built to rank.",
  "description": "We fix the technical issues that stop search engines from reading your site, improve your pages and content around the words your customers search for, and build local visibility, including your Google Business Profile.\n\nWork happens in monthly cycles, with a clear list of what changed.",
  "why": "When someone searches for what you sell, the businesses that appear first get the visit. SEO puts you in that spot without paying for every click.\n\nIt builds over time: the work done this month keeps bringing visitors in the months after.",
  "includes": [
   "Site and keyword audit",
   "On-page and technical fixes",
   "Content plan and new pages",
   "Local search and Google Business Profile",
   "Monthly ranking and traffic report"
  ]
 },
 {
  "title": "GEO",
  "category": "Digital Marketing",
  "icon": "auto_awesome",
  "summary": "Make your brand easy for AI tools to understand, trust and mention.",
  "description": "GEO (Generative Engine Optimisation) helps AI tools such as ChatGPT, Gemini and Google's AI answers understand your business and mention it when people ask for recommendations.\n\nWe make sure your business is described clearly and consistently on your website and in the places AI tools read from.",
  "why": "More people now ask an AI assistant for a recommendation instead of scrolling through search results. If the AI does not know you, you are not in the answer.\n\nGood SEO helps, and GEO adds clear, consistent information about who you are, what you do and where you work.",
  "includes": [
   "Review of how AI tools describe your business today",
   "Clear, consistent business descriptions",
   "Structured content and schema markup",
   "Monthly check of AI mentions"
  ]
 },
 {
  "title": "AEO",
  "category": "Digital Marketing",
  "icon": "quiz",
  "summary": "Clear question-and-answer content that wins snippets and voice answers.",
  "description": "AEO (Answer Engine Optimisation) structures your content so that a question gets a clear, direct answer from your page. That is what featured snippets, voice assistants and AI answers pick up.\n\nWe turn your customers' real questions into headings, short answers and FAQs.",
  "why": "People search in questions: how much does it cost, how do I start, where can I find it. A page that answers in one or two clear sentences is more likely to be shown as the answer.\n\nIt also makes your site easier to read, which helps visitors decide to contact you.",
  "includes": [
   "Customer question research",
   "FAQ and answer-first page rewrites",
   "FAQ schema markup",
   "Tracking of snippet and answer wins"
  ]
 },
 {
  "title": "Social media marketing",
  "category": "Digital Marketing",
  "icon": "share",
  "summary": "Content calendars and short-form video that build steady demand.",
  "description": "We plan your content calendar, create the posts and short videos, publish them and reply to comments, so your accounts stay active and on-brand.\n\nWe report on what people respond to, then do more of it.",
  "why": "Customers check your social pages before they buy or message you. An active, consistent account builds trust, and steady content keeps your brand in front of people until they are ready to buy.",
  "includes": [
   "Monthly content calendar",
   "Post and short-video creation",
   "Publishing and community replies",
   "Monthly performance report"
  ]
 },
 {
  "title": "Ads management",
  "category": "Digital Marketing",
  "icon": "ads_click",
  "summary": "Google, Meta and TikTok campaigns with weekly creative testing.",
  "description": "We set up and run paid campaigns on Google, Meta (Facebook and Instagram) and TikTok, write and test the ads, and adjust budgets every week toward what brings enquiries.\n\nAd spend is paid by you directly to the platform.",
  "why": "Ads reach people right now, while SEO and social media build over time. They suit launches, offers and any moment you need enquiries quickly.\n\nWithout testing and tracking, ad budget is easily wasted. Weekly management keeps spend tied to results.",
  "includes": [
   "Campaign set-up and conversion tracking",
   "Audience and keyword targeting",
   "Weekly creative testing",
   "Budget optimisation",
   "Monthly spend and results report"
  ]
 },
 {
  "title": "Graphic design",
  "category": "Creative and Design",
  "icon": "brush",
  "summary": "Social creatives, decks and print collateral.",
  "description": "Social media graphics, presentation decks, flyers, brochures and other print and digital material, designed to match your brand.\n\nYou receive editable files so you can reuse them.",
  "why": "People judge a business in seconds by how it looks. Consistent, clean design makes you look established and makes your message easier to read.",
  "includes": [
   "Social media creatives",
   "Decks, flyers and brochures",
   "Print-ready and web-ready files",
   "Source files you own"
  ]
 },
 {
  "title": "Branding",
  "category": "Creative and Design",
  "icon": "diamond",
  "summary": "Logos, voice and brand guidelines built to scale.",
  "description": "We create or refresh your logo, colours, fonts and tone of voice, and put them into a brand guide you can hand to any designer or printer.",
  "why": "A clear brand makes you recognisable and consistent everywhere, from your website to your invoices. It helps customers remember you and choose you over similar competitors.",
  "includes": [
   "Logo and colour palette",
   "Typography and tone of voice",
   "Brand guidelines document",
   "Logo files for print and web"
  ]
 },
 {
  "title": "UI design",
  "category": "Creative and Design",
  "icon": "devices",
  "summary": "Clean web and mobile interfaces.",
  "description": "We design the screens of your website or app: layout, navigation, buttons and forms, with attention to how people actually move through them.\n\nYou approve clickable designs before any code is written.",
  "why": "A confusing screen loses customers before they reach the buy or contact button. Good interface design makes it easy to do what you want visitors to do, and avoids costly rebuilds later.",
  "includes": [
   "Page and screen layouts",
   "Mobile and desktop versions",
   "Clickable prototype",
   "Design files ready for developers"
  ]
 },
 {
  "title": "Photo editing",
  "category": "Creative and Design",
  "icon": "photo_filter",
  "summary": "Retouching, colour grading and product polish.",
  "description": "Retouching, colour correction, background clean-up and consistent colour grading for product and brand photos.\n\nWe return web-ready images in the sizes you need.",
  "why": "Customers cannot touch your product, so the photo does the selling. Clean, consistent photos look more professional and help people see exactly what they are buying.",
  "includes": [
   "Retouching and clean-up",
   "Background removal",
   "Colour correction and grading",
   "Web-ready exports"
  ]
 },
 {
  "title": "Website design",
  "category": "Development and Automation",
  "icon": "web",
  "summary": "Fast, conversion-ready websites.",
  "description": "We design and build a fast, mobile-friendly website with clear pages, an easy way to contact you and the basics of SEO built in.\n\nWe also connect analytics so you can see who visits.",
  "why": "Your website is where customers check you out, whether they came from Google, social media or a friend. Most of them visit on a phone, so a slow or confusing site loses enquiries.",
  "includes": [
   "Design and build of your pages",
   "Mobile-first layout",
   "Contact form and WhatsApp link",
   "Basic SEO and Google Analytics set-up",
   "Handover and training"
  ]
 },
 {
  "title": "Software development",
  "category": "Development and Automation",
  "icon": "terminal",
  "summary": "Custom web apps, portals and integrations.",
  "description": "Custom web applications, customer portals, dashboards and integrations built around how your business works, with a clear scope agreed before we start.",
  "why": "When spreadsheets and manual steps slow you down, or off-the-shelf tools do not fit your process, custom software removes the workarounds and keeps your data in one place.",
  "includes": [
   "Requirements and scope",
   "Web app or portal build",
   "Database and admin dashboard",
   "Integrations with tools you already use",
   "Documentation and handover"
  ]
 },
 {
  "title": "AI automation",
  "category": "Development and Automation",
  "icon": "smart_toy",
  "summary": "Lead qualification, enrichment and reporting workflows.",
  "description": "We find the repetitive tasks, such as qualifying leads, answering common questions, enriching contacts and building reports, and automate them with AI-assisted workflows.\n\nA person stays in charge of the decisions that matter.",
  "why": "Manual copy-pasting and follow-ups take hours your team could spend with customers. Automating them speeds up replies and reduces mistakes.",
  "includes": [
   "Workflow review",
   "Lead qualification and routing",
   "Automated reports and follow-ups",
   "Chatbot or assistant set-up",
   "Testing and handover"
  ]
 }
]


def seed_services():
    for i, sv in enumerate(SERVICES_SEED):
        if not Service.query.filter_by(title=sv["title"]).first():
            o = Service()
            fill(o, {**sv, "includes": "\n".join(sv["includes"]), "sort": i})
            db.session.add(o)


def ensure_columns():
    """Add the new columns to tables that already exist (keeps your current data)."""
    from sqlalchemy import inspect, text
    insp = inspect(db.engine)
    want = {"message": {"reply": "TEXT", "replied_at": "TIMESTAMP"},
            "subscriber": {"status": "VARCHAR(20) DEFAULT 'Subscriber'", "notes": "TEXT"}}
    for table, cols in want.items():
        have = {c["name"] for c in insp.get_columns(table)}
        for name, ddl in cols.items():
            if name not in have:
                db.session.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
    db.session.commit()


def bootstrap():
    """Runs on every start. The two one-time steps are remembered so deleted items stay deleted."""
    ensure_columns()
    if not db.session.get(Setting, "_services_seeded"):
        seed_services()
        db.session.add(Setting(k="_services_seeded", v="1"))
    if not db.session.get(Setting, "_socials_seeded"):
        cur = {s.k: s.v for s in Setting.query.all()}
        for i, (k, name) in enumerate(OLD_SOCIAL_KEYS):
            if cur.get(k):
                db.session.add(Social(name=name, url=cur[k], sort=i))
        db.session.add(Setting(k="_socials_seeded", v="1"))
    db.session.commit()


with app.app_context():
    db.create_all()
    bootstrap()


@app.cli.command("seed")
def seed():
    """flask --app app seed : adds starter content (safe to run more than once)."""
    def add(model, **kw):
        key = kw.get("slug") or kw.get("title") or kw.get("name")
        field = "slug" if "slug" in kw else ("title" if "title" in kw else "name")
        if not model.query.filter(getattr(model, field) == key).first():
            o = model(); fill(o, kw)
            if "slug" in kw: o.slug = kw["slug"]
            db.session.add(o)
    for i, (t, c, e, d) in enumerate([
        ("GEO vs SEO: How AI Search Changes Visibility", "SEO and GEO", "SEO gets you listed. GEO gets you mentioned. Here is how the two work together.", "2026-12-01"),
        ("What Is AEO and How to Structure Content for Answer Engines", "SEO and GEO", "Write so that a question gets a clear answer from your page.", "2026-11-24"),
        ("Why Every Nairobi Business Needs a Fast, Mobile-First Website", "Websites", "Most customers first meet your business on a phone. Make that visit easy.", "2026-11-17"),
        ("Reading Your Google Analytics Dashboard Without the Overwhelm", "Analytics", "You only need a handful of numbers to see how your website is doing.", "2026-11-10")]):
        add(Post, slug=slugify(t), title=t, category=c, excerpt=e, body=e, published_at=d + "T09:00:00+03:00")
    projs = [
        ("Vivera Growth Website", "Development", "Our own agency website: services, portfolio, blog and a lead-capture contact pathway.", "React, Tailwind, Flask API", "Pages for services, portfolio, blog, pricing and contact\nUSD and KES pricing switch\nContact and newsletter forms connected to a Flask API", ""),
        ("BomaHealth", "Development", "A collaborative healthcare technology project built as part of a team.", "", "", "https://github.com/bkibet-dev/BomaHealth"),
        ("Inventory System", "Development", "A business application focused on inventory-management workflows.", "", "", "https://github.com/Patience1m/inventory-system"),
        ("NextGen for Earth", "Development", "A modern multi-page information platform for funders, partners, researchers and interns.", "Details on request", "Reusable frontend components and a Flask REST API\nContent dashboard for pages and publications\nSearchable publications library\nContact and enquiry forms, newsletter sign-up\nRole-based access: admin, moderator, editor\nCloudinary media uploads, Docker Compose and CI/CD\nGoogle Analytics set up", ""),
        ("Confidential Client", "Marketing", "Technology and business client under NDA. Name and figures withheld.", "", "SEO and social media marketing\nGEO and B2B, B2C and B2D marketing\nBranding and consultation\nA Google Analytics dashboard showing website visitors", "")]
    for i, (t, c, s, tg, dt, ln) in enumerate(projs):
        add(Project, title=t, category=c, summary=s, tags=tg, details=dt, link=ln, sort=i)
    add(Team, name="Patience Mutisya", role="Founder and CEO", sort=0, linkedin="https://www.linkedin.com/in/patience-mutisya-a3063b3b1",
        bio="Patience is a full-stack developer and digital marketer who founded Vivera Growth in Nairobi in 2025 to give growing businesses marketing, branding and web development from one team.\n\nShe leads strategy and technology. She is certified in Digital Marketing (Perfect Learning Hub, 2026) and Software Engineering (Moringa School, 2026).")
    add(Team, name="Rebecca Wambua", role="Co-Founder and Managing Director", sort=1, bio="Rebecca is the Co-Founder and Managing Director of Vivera Growth.")
    for i, (n, u) in enumerate([("Instagram", "https://www.instagram.com/vivera.growth"),
                                ("Facebook", "https://www.facebook.com/people/Vivera-Growth/61594429405959/"),
                                ("LinkedIn", "https://www.linkedin.com/in/vivera-growth-a3aa7b443"),
                                ("TikTok", "https://www.tiktok.com/@savera.growth")]):
        add(Social, name=n, url=u, sort=i)
    seed_services()
    for k, v in {"email": "growthvivera@gmail.com", "phone": "+254 723 142 646", "whatsapp": "254723142646",
                 "hours": "Mon to Fri, 8:30 AM to 6:00 PM EAT", "location": "Nairobi, Kenya, serving clients remotely"}.items():
        if not db.session.get(Setting, k):
            db.session.add(Setting(k=k, v=v))
    db.session.commit()
    print("Seeded.")


if __name__ == "__main__":
    app.run(debug=True, port=int(os.getenv("PORT", "5000")))