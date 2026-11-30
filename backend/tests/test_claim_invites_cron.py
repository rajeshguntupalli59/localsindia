"""Daily claim-invite cron: each address once ever, skips claimed / unsubscribed /
under-review, respects the daily cap.

The test DB is shared across the session, so each test first drains invites for
businesses other tests left behind, then checks only its own (uuid-tagged) addresses."""
import asyncio
import uuid
from unittest.mock import patch

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import settings
from tests.conftest import _make_engine

SECRET = "test_cron_secret"


async def _add(*objs):
    engine = _make_engine()
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        s.add_all(objs)
        await s.commit()
    await engine.dispose()


@pytest.fixture
def sent(monkeypatch):
    out = []

    async def fake_send(**kw):
        out.append(kw)
        return True

    async def no_sleep(_):
        return None
    monkeypatch.setattr("app.routers.business_outreach.send_claim_invite_email", fake_send)
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    return out


async def _run(client, limit=25):
    with patch.object(settings, "CRON_SECRET", SECRET):
        r = await client.post(f"/api/v1/cron/claim-invites?secret={SECRET}&limit={limit}")
    assert r.status_code == 200, r.text
    return r.json()


async def _drain(client, sent, monkeypatch) -> int:
    """Invite everything already in the DB; returns today's automatic count."""
    monkeypatch.setattr("app.routers.business_outreach.DAILY_AUTO_INVITES", 10 ** 6)
    while True:
        r = await _run(client, limit=50)
        if r["addresses_left"] == 0 or r["sent"] == 0:
            sent.clear()
            return r["sent_today"]


@pytest.mark.asyncio
async def test_each_address_once_and_skips(client, admin_client, city, category, sent, monkeypatch):
    _, admin_user = admin_client
    from app.models.business import Business
    from app.models.business_claim import BusinessClaim
    from app.models.business_outreach import BusinessOutreach
    from app.routers.business_outreach import UNSUBSCRIBED
    await _drain(client, sent, monkeypatch)
    t = uuid.uuid4().hex[:8]

    def biz(name, email, owner=None):
        return Business(city_id=city.id, category_id=category.id, name=name, email=f"{email}.{t}.in", owner_id=owner)

    chain_a, chain_b = biz("Chain A", "info@chain"), biz("Chain B", "info@chain")
    fresh = biz("Fresh Shop", "owner@fresh")
    claimed = biz("Claimed Shop", "me@claimed", owner=admin_user.id)
    claimed_sibling = biz("Claimed Sibling", "me@claimed")   # same address as a claimed business
    emailed, unsub, review = biz("Emailed", "x@emailed"), biz("Unsub", "x@unsub"), biz("Review", "x@review")
    await _add(chain_a, chain_b, fresh, claimed, claimed_sibling, emailed, unsub, review)
    await _add(
        BusinessOutreach(business_id=emailed.id, outcome="email_sent", note="old"),
        BusinessOutreach(business_id=unsub.id, outcome="not_interested", note=UNSUBSCRIBED),
        BusinessClaim(business_id=review.id, user_id=admin_user.id, method="documents", status="pending"),
    )

    first = await _run(client)
    assert sorted(k["to"] for k in sent) == [f"info@chain.{t}.in", f"owner@fresh.{t}.in"]
    assert first["sent"] == 2 and first["failed"] == 0 and first["addresses_left"] == 0
    assert all(k["business_url"].endswith("?claim=1") for k in sent)

    # Run again: nobody gets a second email, ever
    again = await _run(client)
    assert again["sent"] == 0 and len(sent) == 2


@pytest.mark.asyncio
async def test_daily_cap(client, city, category, sent, monkeypatch):
    from app.models.business import Business
    today = await _drain(client, sent, monkeypatch)
    monkeypatch.setattr("app.routers.business_outreach.DAILY_AUTO_INVITES", today + 2)
    t = uuid.uuid4().hex[:8]
    await _add(*[Business(city_id=city.id, category_id=category.id, name=f"Shop {i}", email=f"s{i}@{t}.in")
                 for i in range(4)])
    assert (await _run(client, limit=50))["sent"] == 2
    capped = await _run(client, limit=50)
    assert capped["sent"] == 0 and capped["sent_today"] == today + 2 and capped["addresses_left"] == 2


@pytest.mark.asyncio
async def test_stops_after_three_failures(client, city, category, sent, monkeypatch):
    from app.models.business import Business
    await _drain(client, sent, monkeypatch)
    calls = []

    async def failing(**kw):
        calls.append(kw)
        return False
    monkeypatch.setattr("app.routers.business_outreach.send_claim_invite_email", failing)
    t = uuid.uuid4().hex[:8]
    await _add(*[Business(city_id=city.id, category_id=category.id, name=f"Shop {i}", email=f"f{i}@{t}.in")
                 for i in range(6)])
    r = await _run(client)
    assert r["sent"] == 0 and r["failed"] == 3 and len(calls) == 3


@pytest.mark.asyncio
async def test_needs_cron_secret(client):
    with patch.object(settings, "CRON_SECRET", SECRET):
        assert (await client.post("/api/v1/cron/claim-invites?secret=wrong")).status_code == 403


@pytest.mark.asyncio
async def test_email_progress_summary(client, admin_client, city, category, sent, monkeypatch):
    admin, _ = admin_client
    from sqlalchemy import select
    from app.models.business import Business
    from app.models.business_outreach import BusinessOutreach
    await _drain(client, sent, monkeypatch)
    before = (await admin.get("/api/v1/admin/outreach/email-progress")).json()
    assert before["addresses_left"] == 0
    t = uuid.uuid4().hex[:8]
    shops = [Business(city_id=city.id, category_id=category.id, name=f"P{i}", email=f"p{i}@{t}.in") for i in range(2)]
    await _add(*shops)
    assert (await admin.get("/api/v1/admin/outreach/email-progress")).json()["addresses_left"] == 2

    await _run(client)
    after = (await admin.get("/api/v1/admin/outreach/email-progress")).json()
    assert after["addresses_left"] == 0
    assert after["sent_total"] == before["sent_total"] + 2
    assert after["auto_sent_today"] == before["auto_sent_today"] + 2
    assert after["last_sent_at"] is not None

    # The Follow up tab shows these as automatic
    engine = _make_engine()
    async with async_sessionmaker(engine)() as s:
        notes = (await s.execute(select(BusinessOutreach.note).where(
            BusinessOutreach.business_id.in_([b.id for b in shops])))).scalars().all()
    await engine.dispose()
    assert sorted(notes) == [f"Auto claim email to p0@{t}.in", f"Auto claim email to p1@{t}.in"]


@pytest.mark.asyncio
async def test_email_progress_counts_bounces_and_lists_claimers(client, admin_client, city, category, sent, monkeypatch):
    admin, admin_user = admin_client
    from datetime import datetime, timezone
    from sqlalchemy import update
    from app.models.business import Business
    from app.models.business_claim import BusinessClaim
    await _drain(client, sent, monkeypatch)
    before = (await admin.get("/api/v1/admin/outreach/email-progress")).json()
    t = uuid.uuid4().hex[:8]
    dead = Business(city_id=city.id, category_id=category.id, name="Dead", email=f"gone@{t}.in")
    won = Business(city_id=city.id, category_id=category.id, name=f"Won {t}", email=f"won@{t}.in")
    await _add(dead, won)
    await _run(client)

    async def fake_fetch(days):
        return {dead.email}
    monkeypatch.setattr("app.services.email_svc.fetch_bounced_addresses", fake_fetch)
    with patch.object(settings, "CRON_SECRET", SECRET):
        await client.post(f"/api/v1/cron/email-bounces?secret={SECRET}")

    now = datetime.now(timezone.utc)
    await _add(BusinessClaim(business_id=won.id, user_id=admin_user.id, method="email_otp", status="approved", reviewed_at=now))
    engine = _make_engine()
    async with async_sessionmaker(engine)() as s:
        await s.execute(update(Business).where(Business.id == won.id).values(owner_id=admin_user.id))
        await s.commit()
    await engine.dispose()

    after = (await admin.get("/api/v1/admin/outreach/email-progress")).json()
    assert after["bounced"] == before["bounced"] + 1
    assert after["claimed_after_email"] == before["claimed_after_email"] + 1

    # The Claimed tab says who claimed it and how
    tab = (await admin.get(f"/api/v1/admin/outreach?status=claimed&city_slug={city.slug}&page_size=100")).json()
    mine = next(i for i in tab["items"] if i["id"] == str(won.id))
    assert mine["claim"]["owner_name"] == admin_user.name
    assert mine["claim"]["method"] == "email_otp" and mine["claim"]["claimed_at"] is not None
    assert not [i for i in tab["items"] if i["id"] == str(dead.id)]

    # Bounced business has no phone and no email now, but stays listed as "Wrong email"
    queue = (await admin.get(f"/api/v1/admin/outreach?status=follow_up&city_slug={city.slug}&page_size=100")).json()
    row = next(i for i in queue["items"] if i["id"] == str(dead.id))
    assert row["last_outcome"] == "wrong_email" and row["email"] is None


@pytest.mark.asyncio
async def test_follow_up_shows_newest_first(admin_client, city, category):
    admin, _ = admin_client
    from datetime import datetime, timedelta, timezone
    from app.models.business import Business
    from app.models.business_outreach import BusinessOutreach
    t = uuid.uuid4().hex[:8]
    older = Business(city_id=city.id, category_id=category.id, name="Older", phone="+919876500001", email=f"o@{t}.in")
    newer = Business(city_id=city.id, category_id=category.id, name="Newer", email=f"n@{t}.in")   # no mobile
    await _add(older, newer)
    now = datetime.now(timezone.utc)
    await _add(BusinessOutreach(business_id=older.id, outcome="email_sent", note="a", created_at=now - timedelta(days=2)),
               BusinessOutreach(business_id=newer.id, outcome="email_sent", note="b", created_at=now + timedelta(days=1)))
    items = (await admin.get(f"/api/v1/admin/outreach?status=follow_up&city_slug={city.slug}&page_size=100")).json()["items"]
    ids = [i["id"] for i in items]
    assert ids.index(str(newer.id)) < ids.index(str(older.id))


@pytest.mark.asyncio
async def test_bounced_address_is_never_emailed_again(client, admin_client, city, category, sent, monkeypatch):
    admin, _ = admin_client
    from app.models.business import Business
    await _drain(client, sent, monkeypatch)
    t = uuid.uuid4().hex[:8]
    dead = f"gone_{t}@x.in"
    first = Business(city_id=city.id, category_id=category.id, name="First", email=dead)
    await _add(first)
    await _run(client)
    assert [k["to"] for k in sent] == [dead]
    sent.clear()

    async def fake_fetch(days):
        return {dead}
    monkeypatch.setattr("app.services.email_svc.fetch_bounced_addresses", fake_fetch)
    with patch.object(settings, "CRON_SECRET", SECRET):
        await client.post(f"/api/v1/cron/email-bounces?secret={SECRET}")

    # A later import brings the address back on another business: automatic run skips it
    await _add(Business(city_id=city.id, category_id=category.id, name="Reimported", email=dead))
    r = await _run(client)
    assert r["sent"] == 0 and r["failed"] == 0 and sent == []

    # An admin types it back in: the manual button refuses too
    assert (await admin.put(f"/api/v1/admin/outreach/{first.id}/email", json={"email": dead})).status_code == 200
    blocked = await admin.post(f"/api/v1/admin/outreach/{first.id}/send-email")
    assert blocked.status_code == 409 and "bounced" in blocked.json()["detail"]
    assert sent == []


@pytest.mark.asyncio
async def test_email_progress_admin_only(auth_client):
    user_client, _ = auth_client
    assert (await user_client.get("/api/v1/admin/outreach/email-progress")).status_code == 403


DSN = (b"From: Mail Delivery System <MAILER-DAEMON@p3plibsmtp.secureserver.net>\r\n"
       b"Subject: Message Delivery Failure\r\n\r\n"
       b"Final-Recipient: rfc822; Gone@Dead.IN\r\nStatus: 5.1.1\r\n"
       b"Diagnostic-Code: smtp; 550 5.1.1 does not exist\r\n")


def test_bounced_recipients_parses_dsn_only():
    from app.services.email_svc import bounced_recipients
    reply = (b"From: Owner <owner@shop.in>\r\nSubject: Re: claim\r\n\r\n"
             b"Final-Recipient: rfc822; not@bounce.in\r\n")   # a normal reply is ignored
    gmail = (b"From: postmaster@gmail.com\r\nSubject: Delivery Status Notification (Failure)\r\n\r\n"
             b"X-Failed-Recipients: x@gm.in\r\nFinal-Recipient: rfc822; support@localsindia.com\r\n")
    assert bounced_recipients([DSN, reply, gmail]) == {"gone@dead.in", "x@gm.in"}


def test_bounced_recipients_yahoo_quoted_original():
    from app.services.email_svc import bounced_recipients
    nl = b"\r\n"
    yahoo = nl.join([b"From: MAILER-DAEMON@yahoo.com", b"To: support@localsindia.com", b"Subject: Failure Notice", b"",
                     b"Final-Recipient: rfc822; support@localsindia.com", b"Status: 5.0.0", b"",
                     b"From: LocalsIndia <support@localsindia.com>", b"To: Balaji.Hospital@yahoo.com", b""])
    assert bounced_recipients([yahoo]) == {"balaji.hospital@yahoo.com"}


@pytest.mark.asyncio
async def test_email_bounces_removes_dead_addresses(client, city, category, sent, monkeypatch):
    from sqlalchemy import select
    from app.models.business import Business
    from app.models.business_outreach import BusinessOutreach
    await _drain(client, sent, monkeypatch)
    t = uuid.uuid4().hex[:8]
    dead, alive = f"gone@{t}.in", f"ok@{t}.in"
    a, b2, keep = (Business(city_id=city.id, category_id=category.id, name=n, email=e)
                   for n, e in (("A", dead), ("A2", dead), ("Keep", alive)))
    await _add(a, b2, keep)
    await _run(client)                     # invites go out (one per address)

    async def fake_fetch(days):
        return {dead}
    monkeypatch.setattr("app.services.email_svc.fetch_bounced_addresses", fake_fetch)
    with patch.object(settings, "CRON_SECRET", SECRET):
        r = await client.post(f"/api/v1/cron/email-bounces?secret={SECRET}")
        again = await client.post(f"/api/v1/cron/email-bounces?secret={SECRET}")
    assert r.json() == {"bounced_addresses": 1, "businesses_updated": 2}
    assert again.json()["businesses_updated"] == 0          # idempotent

    engine = _make_engine()
    async with async_sessionmaker(engine)() as s:
        emails = dict((await s.execute(select(Business.name, Business.email).where(
            Business.id.in_([a.id, b2.id, keep.id])))).all())
        notes = (await s.execute(select(BusinessOutreach.note).where(
            BusinessOutreach.business_id.in_([a.id, b2.id])))).scalars().all()
    await engine.dispose()
    assert emails == {"A": None, "A2": None, "Keep": alive}
    assert len(notes) == 1 and notes[0].endswith("email removed)")


# --- One-time reminder (claim-reminders cron) -------------------------------------------

@pytest.fixture
def reminded(monkeypatch):
    out = []

    async def fake_send(**kw):
        out.append(kw)
        return True
    monkeypatch.setattr("app.routers.business_outreach.send_claim_reminder_email", fake_send)
    return out


async def _run_reminders(client, limit=50):
    with patch.object(settings, "CRON_SECRET", SECRET):
        r = await client.post(f"/api/v1/cron/claim-reminders?secret={SECRET}&limit={limit}")
    assert r.status_code == 200, r.text
    return r.json()


async def _drain_reminders(client, reminded, monkeypatch):
    monkeypatch.setattr("app.routers.business_outreach.DAILY_AUTO_INVITES", 10 ** 6)
    while (await _run_reminders(client))["sent"]:
        pass
    reminded.clear()


@pytest.mark.asyncio
async def test_reminder_once_only_to_due_unclaimed(client, admin_client, city, category, sent, reminded, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.models.business import Business
    from app.models.business_outreach import BusinessOutreach
    from app.routers.business_outreach import UNSUBSCRIBED
    _, admin_user = admin_client
    await _drain(client, sent, monkeypatch)
    await _drain_reminders(client, reminded, monkeypatch)
    t = uuid.uuid4().hex[:8]
    old, recent = datetime.now(timezone.utc) - timedelta(days=31), datetime.now(timezone.utc) - timedelta(days=5)

    def biz(name, email, owner=None):
        return Business(city_id=city.id, category_id=category.id, name=name, email=f"{email}.{t}.in", owner_id=owner)

    due, too_soon, twice = biz("Due", "x@due"), biz("Soon", "x@soon"), biz("Twice", "x@twice")
    unsub, claimed, claimed_sib = biz("Unsub", "x@unsub"), biz("Claimed", "x@cl", owner=admin_user.id), biz("Sib", "x@cl")
    never = biz("Never emailed", "x@never")   # first-invite queue's job, not the reminder's
    bounced, rejected, pending = biz("Bounced", "x@bounced"), biz("Rejected", "x@rejected"), biz("Pending", "x@pending")
    await _add(due, too_soon, twice, unsub, claimed, claimed_sib, never, bounced, rejected, pending)

    def mail(b, when, note="Auto claim email"):
        return BusinessOutreach(business_id=b.id, outcome="email_sent", note=f"{note} to {b.email}", created_at=when)
    from app.models.business_claim import BusinessClaim
    from app.routers.business_outreach import BOUNCED
    await _add(mail(due, old), mail(too_soon, recent), mail(twice, old), mail(twice, old),
               mail(unsub, old), BusinessOutreach(business_id=unsub.id, outcome="not_interested", note=UNSUBSCRIBED),
               mail(claimed_sib, old),
               # bounced (address left on the business, e.g. re-imported) - still never emailed
               BusinessOutreach(business_id=bounced.id, outcome="email_sent",
                                note=f"Auto claim email to {bounced.email}{BOUNCED}", created_at=old),
               mail(rejected, old), mail(pending, old),
               BusinessClaim(business_id=rejected.id, user_id=admin_user.id, method="documents", status="rejected"),
               BusinessClaim(business_id=pending.id, user_id=admin_user.id, method="documents", status="pending"))

    r = await _run_reminders(client)
    assert [m["to"] for m in reminded] == [due.email]
    assert r["sent"] == 1 and r["addresses_left"] == 0

    reminded.clear()
    assert (await _run_reminders(client))["sent"] == 0 and reminded == []   # never a second reminder


@pytest.mark.asyncio
async def test_reminders_share_daily_cap(client, city, category, sent, reminded, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.models.business import Business
    from app.models.business_outreach import BusinessOutreach
    today = await _drain(client, sent, monkeypatch)
    await _drain_reminders(client, reminded, monkeypatch)
    today += len(reminded)
    t = uuid.uuid4().hex[:8]
    old = datetime.now(timezone.utc) - timedelta(days=40)
    shops = [Business(city_id=city.id, category_id=category.id, name=f"R{i}", email=f"r{i}@{t}.in") for i in range(3)]
    await _add(*shops)
    await _add(*[BusinessOutreach(business_id=b.id, outcome="email_sent", note=f"x to {b.email}", created_at=old)
                 for b in shops])
    # reminders count toward the same 100/day automatic total as first invites
    monkeypatch.setattr("app.routers.business_outreach._sent_today",
                        lambda db, auto_only: _const(today))
    monkeypatch.setattr("app.routers.business_outreach.DAILY_AUTO_INVITES", today + 2)
    r = await _run_reminders(client)
    assert r["sent"] == 2 and r["addresses_left"] == 1


async def _const(v):
    return v


@pytest.mark.asyncio
async def test_reminder_needs_cron_secret(client):
    r = await client.post("/api/v1/cron/claim-reminders?secret=wrong")
    assert r.status_code in (403, 503)
