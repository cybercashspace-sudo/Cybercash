from backend.core.security import create_access_token
from backend.models import Agent, AgentProfile, User


def _headers(email: str):
    token = create_access_token(data={"sub": email})
    return {"Authorization": f"Bearer {token}"}


def _agent(db_session, *, email: str, status: str, kyc_status: str):
    user = User(
        email=email,
        full_name="Agent Manager Test",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
        is_admin=False,
        is_agent=True,
        role="agent",
    )
    db_session.add(user)
    db_session.flush()
    agent = Agent(user_id=user.id, status=status, commission_rate=0.02)
    db_session.add(agent)
    db_session.add(AgentProfile(user_id=user.id, kyc_status=kyc_status))
    db_session.commit()
    db_session.refresh(agent)
    return user, agent


def test_admin_can_list_agents_with_user_details(client, db_session, admin_auth_headers):
    user, agent = _agent(
        db_session,
        email="agent-list@example.com",
        status="active",
        kyc_status="approved",
    )

    response = client.get("/admin/agents", headers=admin_auth_headers)

    assert response.status_code == 200, response.text
    record = next(row for row in response.json() if row["id"] == agent.id)
    assert record["user"]["email"] == user.email
    assert record["user"]["full_name"] == "Agent Manager Test"


def test_admin_can_suspend_and_reactivate_kyc_approved_agent(client, db_session, admin_auth_headers):
    _user, agent = _agent(
        db_session,
        email="agent-status@example.com",
        status="active",
        kyc_status="approved",
    )

    suspended = client.put(
        f"/admin/agents/{agent.id}/status",
        headers=admin_auth_headers,
        json={"status": "suspended"},
    )
    assert suspended.status_code == 200, suspended.text
    assert suspended.json()["status"] == "suspended"

    reactivated = client.put(
        f"/admin/agents/{agent.id}/status",
        headers=admin_auth_headers,
        json={"status": "active"},
    )
    assert reactivated.status_code == 200, reactivated.text
    assert reactivated.json()["status"] == "active"


def test_admin_cannot_reactivate_agent_without_approved_kyc(client, db_session, admin_auth_headers):
    _user, agent = _agent(
        db_session,
        email="agent-kyc-gate@example.com",
        status="suspended",
        kyc_status="pending_admin_review",
    )

    response = client.put(
        f"/admin/agents/{agent.id}/status",
        headers=admin_auth_headers,
        json={"status": "active"},
    )

    assert response.status_code == 409
    db_session.expire_all()
    assert db_session.query(Agent).filter_by(id=agent.id).one().status == "suspended"


def test_non_admin_cannot_manage_agent_status(client, db_session):
    user, agent = _agent(
        db_session,
        email="agent-forbidden@example.com",
        status="active",
        kyc_status="approved",
    )

    response = client.put(
        f"/admin/agents/{agent.id}/status",
        headers=_headers(user.email),
        json={"status": "suspended"},
    )

    assert response.status_code == 403

