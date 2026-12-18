import pytest
from pydantic import ValidationError

from app.config import normalize_database_url
from tests.conftest import (
    TEST_EMAIL_SETTINGS,
    TEST_RATE_LIMIT_SETTINGS,
    TEST_REFRESH_SETTINGS,
    TEST_STORAGE_SETTINGS,
    TEST_STRIPE_SETTINGS,
    TEST_TWILIO_SETTINGS,
    TEST_WEB_SERVICE_SETTINGS,
    make_settings,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("postgres://u:p@host:5432/db", "postgresql+asyncpg://u:p@host:5432/db"),
        ("postgresql://u:p@host:5432/db", "postgresql+asyncpg://u:p@host:5432/db"),
        ("postgresql+asyncpg://u:p@host:5432/db", "postgresql+asyncpg://u:p@host:5432/db"),
    ],
)
def test_database_url_is_normalized_to_asyncpg(raw: str, expected: str) -> None:
    assert normalize_database_url(raw) == expected
    assert make_settings(database_url=raw).database_url == expected


def test_database_url_with_another_scheme_is_rejected() -> None:
    with pytest.raises(ValidationError, match="DATABASE_URL"):
        make_settings(database_url="mysql://u:p@host/db")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", []),
        ("https://jackfixit.invalid", ["https://jackfixit.invalid"]),
        (
            " https://a.invalid/ ,https://b.invalid:8443,, ",
            ["https://a.invalid", "https://b.invalid:8443"],
        ),
    ],
)
def test_cors_origins_are_parsed_from_csv(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: list[str]
) -> None:
    monkeypatch.setenv("CORS_ORIGINS", raw)

    assert make_settings().cors_origins == expected


def test_cors_wildcard_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", "*")

    with pytest.raises(ValidationError, match="explicit origins"):
        make_settings()


def test_empty_sentry_dsn_disables_sentry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SENTRY_DSN", "")

    assert make_settings().sentry_dsn is None


@pytest.mark.parametrize("app_env", ["staging", "production"])
def test_jwt_secret_required_in_staging_and_production(app_env: str) -> None:
    short = "s" * 31
    with pytest.raises(ValidationError, match="JWT_SECRET") as missing:
        make_settings(app_env=app_env, jwt_secret=None)
    with pytest.raises(ValidationError, match="JWT_SECRET") as too_short:
        make_settings(app_env=app_env, jwt_secret=short)

    # The error names the variable but never prints its value.
    assert short not in str(too_short.value)
    assert "JWT_SECRET" in str(missing.value)
    secret = "s" * 32
    settings = make_settings(
        app_env=app_env,
        jwt_secret=secret,
        **TEST_STORAGE_SETTINGS,
        **TEST_TWILIO_SETTINGS,
        **TEST_RATE_LIMIT_SETTINGS,
        **TEST_REFRESH_SETTINGS,
        **TEST_WEB_SERVICE_SETTINGS,
        **TEST_EMAIL_SETTINGS,
        **TEST_STRIPE_SETTINGS,
    )
    assert settings.jwt_secret is not None


@pytest.mark.parametrize("app_env", ["development", "test"])
def test_jwt_secret_optional_in_development(app_env: str) -> None:
    assert make_settings(app_env=app_env, jwt_secret=None).jwt_secret is None
    # An empty JWT_SECRET= line in .env means unset.
    assert make_settings(app_env=app_env, jwt_secret="").jwt_secret is None


@pytest.mark.parametrize("app_env", ["staging", "production"])
def test_secret_required_in_staging_and_production(app_env: str) -> None:
    deployed = {
        "app_env": app_env,
        "jwt_secret": "s" * 32,
        **TEST_STORAGE_SETTINGS,
        **TEST_TWILIO_SETTINGS,
    }
    short = "k" * 31

    with pytest.raises(ValidationError, match="RATE_LIMIT_KEY_SECRET") as missing:
        make_settings(**deployed)
    with pytest.raises(ValidationError, match="RATE_LIMIT_KEY_SECRET"):
        make_settings(**deployed, rate_limit_key_secret="")
    with pytest.raises(ValidationError, match="RATE_LIMIT_KEY_SECRET") as too_short:
        make_settings(**deployed, rate_limit_key_secret=short)

    # The error names the variable but never prints its value.
    assert short not in str(too_short.value)
    assert "32 characters" in str(missing.value)
    settings = make_settings(
        **deployed,
        **TEST_RATE_LIMIT_SETTINGS,
        **TEST_REFRESH_SETTINGS,
        **TEST_WEB_SERVICE_SETTINGS,
        **TEST_EMAIL_SETTINGS,
        **TEST_STRIPE_SETTINGS,
    )
    assert settings.rate_limit_key_secret is not None


@pytest.mark.parametrize("app_env", ["development", "test"])
def test_rate_limit_key_secret_optional_in_development(app_env: str) -> None:
    assert make_settings(app_env=app_env).rate_limit_key_secret is None
    assert make_settings(app_env=app_env, rate_limit_key_secret="").rate_limit_key_secret is None


def test_rate_limit_key_secret_is_masked() -> None:
    settings = make_settings(**TEST_RATE_LIMIT_SETTINGS)

    assert str(TEST_RATE_LIMIT_SETTINGS["rate_limit_key_secret"]) not in repr(settings)


def test_jwt_secret_is_masked() -> None:
    settings = make_settings(jwt_secret="x" * 40)

    assert "x" * 40 not in repr(settings)


def test_auth_settings_defaults() -> None:
    settings = make_settings()

    assert settings.access_token_ttl_seconds == 900
    assert settings.refresh_token_ttl_seconds == 2_592_000
    assert settings.password_min_length == 10


@pytest.mark.parametrize(
    "field", ["access_token_ttl_seconds", "refresh_token_ttl_seconds", "password_min_length"]
)
@pytest.mark.parametrize("value", [0, -1])
def test_auth_settings_must_be_positive(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        make_settings(**{field: value})


def test_rate_limit_settings_defaults() -> None:
    settings = make_settings()

    assert settings.auth_rate_limit_requests == 10
    assert settings.auth_rate_limit_window_seconds == 60
    assert settings.login_rate_limit_per_email == 5
    assert settings.rate_limit_timeout_seconds == 0.5
    assert settings.forwarded_allow_ips == "127.0.0.1"


@pytest.mark.parametrize(
    "name",
    [
        "auth_rate_limit_requests",
        "auth_rate_limit_window_seconds",
        "login_rate_limit_per_email",
        "rate_limit_timeout_seconds",
    ],
)
@pytest.mark.parametrize("value", [0, -1])
def test_rate_limit_settings_must_be_positive(name: str, value: int) -> None:
    with pytest.raises(ValidationError, match=name):
        make_settings(**{name: value})


def test_rate_limit_settings_come_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_RATE_LIMIT_REQUESTS", "7")
    monkeypatch.setenv("AUTH_RATE_LIMIT_WINDOW_SECONDS", "30")
    monkeypatch.setenv("LOGIN_RATE_LIMIT_PER_EMAIL", "3")
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "10.0.0.0/8,fd00::/8")

    settings = make_settings()

    assert settings.auth_rate_limit_requests == 7
    assert settings.auth_rate_limit_window_seconds == 30
    assert settings.login_rate_limit_per_email == 3
    assert settings.forwarded_allow_ips == "10.0.0.0/8,fd00::/8"


@pytest.mark.parametrize("app_env", ["staging", "production"])
@pytest.mark.parametrize(
    "missing", ["s3_endpoint_url", "s3_bucket", "s3_access_key_id", "s3_secret_access_key"]
)
def test_s3_settings_required_in_staging_and_production(app_env: str, missing: str) -> None:
    secret_value = "test-secret-access-key-not-real"
    # Twilio is required there too; only the S3 setting under test is missing.
    values = {**TEST_TWILIO_SETTINGS, **TEST_STORAGE_SETTINGS, missing: None}

    with pytest.raises(ValidationError, match=missing.upper()) as error:
        make_settings(app_env=app_env, jwt_secret="s" * 32, **values)

    # The error names the variable but never prints a value.
    assert secret_value not in str(error.value)
    settings = make_settings(
        app_env=app_env,
        jwt_secret="s" * 32,
        **TEST_STORAGE_SETTINGS,
        **TEST_TWILIO_SETTINGS,
        **TEST_RATE_LIMIT_SETTINGS,
        **TEST_REFRESH_SETTINGS,
        **TEST_WEB_SERVICE_SETTINGS,
        **TEST_EMAIL_SETTINGS,
        **TEST_STRIPE_SETTINGS,
    )
    assert settings.s3_bucket == TEST_STORAGE_SETTINGS["s3_bucket"]


@pytest.mark.parametrize("app_env", ["development", "test"])
def test_s3_settings_optional_in_development(app_env: str) -> None:
    settings = make_settings(app_env=app_env, s3_endpoint_url="", s3_access_key_id="")

    assert settings.s3_endpoint_url is None
    assert settings.s3_access_key_id is None
    assert settings.s3_secret_access_key is None


def test_s3_secrets_are_masked() -> None:
    settings = make_settings(**TEST_STORAGE_SETTINGS)

    assert "test-secret-access-key-not-real" not in repr(settings)
    assert "test-access-key-id" not in repr(settings)


def test_upload_settings_defaults() -> None:
    settings = make_settings()

    assert settings.s3_region == "auto"
    assert settings.upload_url_ttl_seconds == 300
    assert settings.download_url_ttl_seconds == 300
    assert settings.upload_max_image_bytes == 10 * 1024 * 1024
    assert settings.upload_max_video_bytes == 100 * 1024 * 1024
    assert settings.upload_max_document_bytes == 15 * 1024 * 1024


@pytest.mark.parametrize(
    "name",
    [
        "upload_url_ttl_seconds",
        "download_url_ttl_seconds",
        "upload_max_image_bytes",
        "upload_max_video_bytes",
        "upload_max_document_bytes",
    ],
)
def test_upload_settings_must_be_positive(name: str) -> None:
    with pytest.raises(ValidationError, match=name):
        make_settings(**{name: 0})


@pytest.mark.parametrize("app_env", ["staging", "production"])
@pytest.mark.parametrize(
    "missing", ["twilio_account_sid", "twilio_auth_token", "twilio_verify_service_sid"]
)
def test_twilio_settings_required_in_staging_and_production(app_env: str, missing: str) -> None:
    # Storage is required there too; only the Twilio setting under test is missing.
    values = {**TEST_STORAGE_SETTINGS, **TEST_TWILIO_SETTINGS, missing: None}

    with pytest.raises(ValidationError, match=missing.upper()) as error:
        make_settings(app_env=app_env, jwt_secret="s" * 32, **values)

    # The error names the variable but never prints a value.
    assert "test-twilio-auth-token-not-real" not in str(error.value)
    settings = make_settings(
        app_env=app_env,
        jwt_secret="s" * 32,
        **TEST_TWILIO_SETTINGS,
        **TEST_STORAGE_SETTINGS,
        **TEST_RATE_LIMIT_SETTINGS,
        **TEST_REFRESH_SETTINGS,
        **TEST_WEB_SERVICE_SETTINGS,
        **TEST_EMAIL_SETTINGS,
        **TEST_STRIPE_SETTINGS,
    )
    assert settings.twilio_verify_service_sid == TEST_TWILIO_SETTINGS["twilio_verify_service_sid"]


@pytest.mark.parametrize("app_env", ["development", "test"])
def test_twilio_settings_optional_in_development(app_env: str) -> None:
    settings = make_settings(app_env=app_env, twilio_account_sid="", twilio_auth_token="")

    assert settings.twilio_account_sid is None
    assert settings.twilio_auth_token is None


def test_twilio_auth_token_is_masked() -> None:
    settings = make_settings(**TEST_TWILIO_SETTINGS)

    assert "test-twilio-auth-token-not-real" not in repr(settings)


def test_phone_settings_defaults() -> None:
    settings = make_settings()

    assert settings.phone_allowed_country_codes == ["+1"]
    assert settings.phone_otp_send_limit == 3
    assert settings.phone_otp_check_limit == 5
    assert settings.twilio_timeout_seconds == 5


def test_phone_country_codes_come_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PHONE_ALLOWED_COUNTRY_CODES", " +1, +52 ,")

    assert make_settings().phone_allowed_country_codes == ["+1", "+52"]


@pytest.mark.parametrize("value", ["", "1", "+0", "+12345", "+1,52", "US"])
def test_phone_country_codes_must_be_calling_codes(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("PHONE_ALLOWED_COUNTRY_CODES", value)

    with pytest.raises(ValidationError, match="PHONE_ALLOWED_COUNTRY_CODES"):
        make_settings()


@pytest.mark.parametrize(
    "name", ["phone_otp_send_limit", "phone_otp_check_limit", "twilio_timeout_seconds"]
)
def test_phone_settings_must_be_positive(name: str) -> None:
    with pytest.raises(ValidationError, match=name):
        make_settings(**{name: 0})


@pytest.mark.parametrize("app_env", ["staging", "production"])
@pytest.mark.parametrize("missing", ["resend_api_key", "email_from"])
def test_resend_settings_required_in_staging_and_production(app_env: str, missing: str) -> None:
    # Everything else deployed environments require is set; only the setting under test is not.
    values = {
        **TEST_STORAGE_SETTINGS,
        **TEST_TWILIO_SETTINGS,
        **TEST_RATE_LIMIT_SETTINGS,
        **TEST_REFRESH_SETTINGS,
        **TEST_WEB_SERVICE_SETTINGS,
        **TEST_EMAIL_SETTINGS,
        **TEST_STRIPE_SETTINGS,
    }

    for absent in (None, ""):
        with pytest.raises(ValidationError, match=missing.upper()) as error:
            make_settings(app_env=app_env, jwt_secret="s" * 32, **{**values, missing: absent})
        # The error names the variable but never prints a value.
        assert "re_test_key_not_real" not in str(error.value)
    settings = make_settings(app_env=app_env, jwt_secret="s" * 32, **values)
    assert settings.email_from == TEST_EMAIL_SETTINGS["email_from"]


@pytest.mark.parametrize("app_env", ["development", "test"])
def test_resend_settings_optional_in_development(app_env: str) -> None:
    settings = make_settings(app_env=app_env, resend_api_key="", email_from="")

    assert settings.resend_api_key is None
    assert settings.email_from is None


def test_resend_api_key_is_masked() -> None:
    settings = make_settings(**TEST_EMAIL_SETTINGS)

    assert "re_test_key_not_real" not in repr(settings)


def test_stripe_webhook_settings_defaults() -> None:
    settings = make_settings()

    # Not required anywhere: without the secret the webhook answers 503 (#40).
    assert settings.stripe_webhook_secret is None
    assert settings.stripe_webhook_tolerance_seconds == 300
    assert settings.stripe_webhook_max_body_bytes == 524_288
    assert settings.stripe_webhook_max_attempts == 5
    assert settings.stripe_webhook_retry_backoff_seconds == 10


def test_empty_stripe_webhook_secret_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "")

    assert make_settings().stripe_webhook_secret is None


def test_stripe_webhook_secret_is_masked() -> None:
    settings = make_settings(stripe_webhook_secret="whsec_test_not_real")

    assert "whsec_test_not_real" not in repr(settings)


@pytest.mark.parametrize(
    "name",
    [
        "stripe_webhook_tolerance_seconds",
        "stripe_webhook_max_body_bytes",
        "stripe_webhook_max_attempts",
        "stripe_webhook_retry_backoff_seconds",
    ],
)
def test_stripe_webhook_settings_must_be_positive(name: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(**{name: 0})


def test_password_reset_settings_defaults() -> None:
    settings = make_settings()

    assert settings.password_reset_code_ttl_seconds == 900
    assert settings.password_reset_max_attempts == 5
    assert settings.password_reset_request_limit == 3
    assert settings.password_reset_daily_limit == 5
    assert settings.password_reset_daily_window_seconds == 86_400
    assert settings.resend_timeout_seconds == 5


# Fixture values only: shaped like Stripe keys, but not keys.
LIVE_KEYS = ("sk_live_fixture-not-a-key", "rk_live_fixture-not-a-key")
LIVE_PUBLISHABLE_KEY = "pk_live_fixtureNotAKey"


@pytest.mark.parametrize("app_env", ["staging", "production"])
def test_settings_stripe_required_and_live_key_refused(app_env: str) -> None:
    complete: dict[str, object] = {
        "app_env": app_env,
        "jwt_secret": "s" * 32,
        **TEST_STORAGE_SETTINGS,
        **TEST_TWILIO_SETTINGS,
        **TEST_RATE_LIMIT_SETTINGS,
        **TEST_REFRESH_SETTINGS,
        **TEST_WEB_SERVICE_SETTINGS,
        **TEST_EMAIL_SETTINGS,
        **TEST_STRIPE_SETTINGS,
    }
    assert make_settings(**complete).public_api_url == TEST_STRIPE_SETTINGS["public_api_url"]

    for missing in ("stripe_secret_key", "public_api_url"):
        for absent in (None, ""):
            with pytest.raises(ValidationError, match=missing.upper()) as error:
                make_settings(**{**complete, missing: absent})
            # The error names the variable but never prints a value.
            assert "fixture-not-a-real-key" not in str(error.value)
    with pytest.raises(ValidationError, match="PUBLIC_API_URL must use https"):
        make_settings(**{**complete, "public_api_url": "http://api.example.invalid"})

    for live in LIVE_KEYS:
        if app_env == "production":
            assert make_settings(**{**complete, "stripe_secret_key": live}).stripe_secret_key
        else:
            with pytest.raises(ValidationError, match="live key") as error:
                make_settings(**{**complete, "stripe_secret_key": live})
            assert live not in str(error.value)
    # The publishable key is optional (the payment endpoint answers 503 without it) and
    # follows the same live-key rule (#58).
    assert (
        make_settings(**{**complete, "stripe_publishable_key": ""}).stripe_publishable_key is None
    )
    with_live = {**complete, "stripe_publishable_key": LIVE_PUBLISHABLE_KEY}
    if app_env == "production":
        assert make_settings(**with_live).stripe_publishable_key == LIVE_PUBLISHABLE_KEY
    else:
        with pytest.raises(ValidationError, match="STRIPE_PUBLISHABLE_KEY is a live key"):
            make_settings(**with_live)


@pytest.mark.parametrize("app_env", ["development", "test"])
def test_stripe_settings_optional_in_development(app_env: str) -> None:
    settings = make_settings(
        app_env=app_env, stripe_secret_key="", stripe_publishable_key="", public_api_url=""
    )
    assert settings.stripe_secret_key is None
    assert settings.stripe_publishable_key is None
    assert settings.public_api_url is None
    local = make_settings(app_env=app_env, public_api_url="http://localhost:8000/")
    assert local.public_api_url == "http://localhost:8000"  # http allowed here, no slash
    assert local.payouts_onboarding_app_url == "jackfixit://payouts"
    # Stripe stays in test mode until launch: a live key works in production only.
    for live in LIVE_KEYS:
        with pytest.raises(ValidationError, match="live key"):
            make_settings(app_env=app_env, stripe_secret_key=live)
    with pytest.raises(ValidationError, match="STRIPE_PUBLISHABLE_KEY is a live key"):
        make_settings(app_env=app_env, stripe_publishable_key=LIVE_PUBLISHABLE_KEY)


# Private keys and malformed values (fixtures, not keys): none may pass as the publishable
# key, which the payment endpoint returns to customers (#58, Vault round 1 B1).
NOT_PUBLISHABLE_KEYS = (
    "sk_test_fixtureNotAKey",
    "sk_live_fixtureNotAKey",
    "rk_test_fixtureNotAKey",
    "rk_live_fixtureNotAKey",
    "pk_test_",
    "pk_prod_fixtureNotAKey",
    "pk_test_fixture-not-a-key",
    " pk_test_fixtureNotAKey",
    "pk_test_fixtureNotAKey\n",
    "fixtureNotAKey",
)


@pytest.mark.parametrize("app_env", ["development", "test", "staging", "production"])
@pytest.mark.parametrize("value", NOT_PUBLISHABLE_KEYS)
def test_publishable_key_accepts_only_pk_keys(app_env: str, value: str) -> None:
    deployed: dict[str, object] = (
        {}
        if app_env in {"development", "test"}
        else {
            "jwt_secret": "s" * 32,
            **TEST_STORAGE_SETTINGS,
            **TEST_TWILIO_SETTINGS,
            **TEST_RATE_LIMIT_SETTINGS,
            **TEST_REFRESH_SETTINGS,
            **TEST_WEB_SERVICE_SETTINGS,
            **TEST_EMAIL_SETTINGS,
            **TEST_STRIPE_SETTINGS,
        }
    )
    with pytest.raises(ValidationError, match="must be a Stripe publishable key") as error:
        make_settings(**{**deployed, "app_env": app_env, "stripe_publishable_key": value})
    # The message never repeats the value: it could be a secret pasted in the wrong variable.
    assert "fixtureNotAKey" not in str(error.value)
    assert "fixture-not-a-key" not in str(error.value)


@pytest.mark.parametrize(
    "url", ["api.example.invalid", "ftp://api.example.invalid", "https://", "https://a.b/?x=1"]
)
def test_public_api_url_must_be_absolute_http(url: str) -> None:
    with pytest.raises(ValidationError, match="PUBLIC_API_URL"):
        make_settings(public_api_url=url)


@pytest.mark.parametrize(
    "url", ["jackfixit://payouts?x=1", "jackfixit://payouts#x", "javascript:alert(1)", "a b://c"]
)
def test_payouts_app_url_takes_no_query(url: str) -> None:
    with pytest.raises(ValidationError, match="PAYOUTS_ONBOARDING_APP_URL"):
        make_settings(payouts_onboarding_app_url=url)


def test_stripe_account_reconcile_settings() -> None:
    settings = make_settings()
    assert settings.stripe_account_reconcile_after_seconds == 72_000
    assert settings.stripe_account_list_max_pages == 10
    # Stripe may forget an idempotency key once it is 24 hours old: the lookup must come first.
    for value in (0, 86_400):
        with pytest.raises(ValidationError):
            make_settings(stripe_account_reconcile_after_seconds=value)
    with pytest.raises(ValidationError):
        make_settings(stripe_account_list_max_pages=0)


# Staff invites (#721)


def test_the_invite_url_is_a_page_with_no_query_or_fragment() -> None:
    assert make_settings().panel_invite_url is None
    assert make_settings(panel_invite_url="").panel_invite_url is None
    settings = make_settings(panel_invite_url="http://localhost:3000/admin/invite/")
    assert settings.panel_invite_url == "http://localhost:3000/admin/invite"  # no slash
    assert (settings.staff_invite_ttl_seconds, settings.staff_invite_daily_limit) == (259_200, 5)


@pytest.mark.parametrize(
    "url",
    [
        "https://panel.example.com/admin/invite?x=1",
        "https://panel.example.com/admin/invite#token=a",
        "javascript:alert(1)",
        "/admin/invite",
        "https://",
        "ftp://panel.example.com/admin/invite",
    ],
)
def test_a_bad_invite_url_is_refused(url: str) -> None:
    with pytest.raises(ValidationError, match="PANEL_INVITE_URL"):
        make_settings(panel_invite_url=url)


@pytest.mark.parametrize("app_env", ["staging", "production"])
def test_the_invite_url_is_https_when_deployed(app_env: str) -> None:
    with pytest.raises(ValidationError, match="PANEL_INVITE_URL must use https"):
        make_settings(app_env=app_env, panel_invite_url="http://panel.example.com/admin/invite")
