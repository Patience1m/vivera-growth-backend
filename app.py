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


class Subscriber(Base):
    email = db.Column(db.String(200), unique=True, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=now)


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


class Setting(db.Model):
    k = db.Column(db.String(60), primary_key=True)
    v = db.Column(db.Text)


RES = {"posts": Post, "projects": Project, "team": Team, "events": Event}
SETTING_KEYS = ["email", "phone", "whatsapp", "hours", "location", "instagram", "facebook", "linkedin", "tiktok"]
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


@app.get("/api/settings")
def settings():
    return jsonify({s.k: s.v for s in Setting.query.all()})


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
                   team=Team.query.count(), events=Event.query.count())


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


@app.get("/api/admin/subscribers")
@admin_required
def a_subs():
    return jsonify([s.to_dict() for s in Subscriber.query.order_by(Subscriber.created_at.desc())])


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
    fill(o, d)
    db.session.add(o); db.session.commit()
    return jsonify(ok=True, id=o.id), 201


@app.put("/api/admin/<res>/<int:i>")
@admin_required
def a_update(res, i):
    o = db.get_or_404(RES.get(res) or abort(404), i)
    fill(o, request.get_json(silent=True) or {})
    db.session.commit()
    return jsonify(ok=True)


@app.delete("/api/admin/<res>/<int:i>")
@admin_required
def a_delete(res, i):
    db.session.delete(db.get_or_404(RES.get(res) or abort(404), i)); db.session.commit()
    return jsonify(ok=True)


with app.app_context():
    db.create_all()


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
    for k, v in {"email": "growthvivera@gmail.com", "phone": "+254 723 142 646", "whatsapp": "254723142646",
                 "hours": "Mon to Fri, 8:30 AM to 6:00 PM EAT", "location": "Nairobi, Kenya, serving clients remotely",
                 "instagram": "https://www.instagram.com/vivera.growth",
                 "facebook": "https://www.facebook.com/people/Vivera-Growth/61594429405959/",
                 "linkedin": "https://www.linkedin.com/in/vivera-growth-a3aa7b443",
                 "tiktok": "https://www.tiktok.com/@savera.growth"}.items():
        if not db.session.get(Setting, k):
            db.session.add(Setting(k=k, v=v))
    db.session.commit()
    print("Seeded.")


if __name__ == "__main__":
    app.run(debug=True, port=int(os.getenv("PORT", "5000")))
