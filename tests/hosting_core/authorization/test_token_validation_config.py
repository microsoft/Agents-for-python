# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import pytest

from microsoft_agents.activity import load_configuration_from_env
from microsoft_agents.activity.config import Configuration
from microsoft_agents.hosting.core import AgentAuthConfiguration
from microsoft_agents.hosting.core.authorization.jwt import (
    JwtTokenValidator,
    TokenValidationConfig,
)

from tests._common.jwt_test_utils import generate_rsa_keypair, make_signed_jwt
from tests._common import create_configuration


def _root(**token_validation):
    return create_configuration(
        {
            "connections": {
                "SERVICE_CONNECTION": {
                    "settings": {
                        "client_id": "service-client",
                        "tenant_id": "service-tenant",
                        "anonymous_allowed": True,
                    }
                },
                "MCS": {
                    "settings": {"client_id": "mcs-client", "tenant_id": "mcs-tenant"}
                },
            },
            "token_validation": token_validation,
        },
        is_root=True,
    )


def test_absent_policy_uses_service_connection_and_all_connection_audiences():
    root = _root()
    del root["token_validation"]
    policy = TokenValidationConfig.from_config(root)
    assert policy.tenant_id == "service-tenant"
    assert policy.audiences == ["service-client", "mcs-client"]
    assert policy.anonymous_allowed is True
    assert policy.default_jwt_settings is policy.connections["SERVICE_CONNECTION"]
    assert policy.get_connection_settings("MCS-CLIENT") is policy.connections["MCS"]
    assert policy.get_connection_settings("unmatched") is policy.default_jwt_settings


@pytest.mark.parametrize("source", ["mapping", "configuration", "section", "bound"])
def test_scoped_policy_and_bound_settings_initialization(source):
    values = {
        "audiences": "explicit-client other-client",
        "tenant_id": "explicit-tenant",
        "anonymous_allowed": "true",
        "allowed_callers": ["TRUSTED-CALLER"],
    }
    bound = TokenValidationConfig(
        audiences=["explicit-client", "other-client"],
        tenant_id="explicit-tenant",
        anonymous_allowed=True,
        allowed_callers=frozenset({"trusted-caller"}),
    )
    if source == "mapping":
        policy = TokenValidationConfig.from_config(values)
    else:
        config = {
            "configuration": Configuration(values),
            "section": _root(**values).get_section("token_validation"),
            "bound": bound,
        }[source]
        policy = JwtTokenValidator(config).config

    assert policy == bound
    if source == "bound":
        assert policy is bound


@pytest.mark.parametrize(
    "values, expected",
    [
        ({}, frozenset()),
        ({"allowed_callers": None}, frozenset()),
        ({"allowed_callers": []}, frozenset()),
        ({"allowed_callers": "*"}, frozenset()),
        ({"allowed_callers": ["TRUSTED-CALLER", "*"]}, frozenset()),
        ({"allowed_callers": "TRUSTED-CALLER"}, frozenset({"trusted-caller"})),
        ({"allowed_callers": [" * "]}, frozenset({" * "})),
    ],
)
def test_allowed_callers_binding_preserves_unrestricted_and_exact_wildcard_semantics(
    values, expected
):
    policy = TokenValidationConfig.from_config(_root(**values))

    assert policy.allowed_callers == expected


def test_allowed_callers_binding_does_not_mutate_source_configuration():
    config = _root(allowed_callers=["CALLER-A", "caller-a", "CALLER-B"])
    source_callers = config["token_validation"]["allowed_callers"]

    policy = TokenValidationConfig.from_config(config)
    assert source_callers == ["CALLER-A", "caller-a", "CALLER-B"]
    source_callers.clear()

    assert policy.allowed_callers == frozenset({"caller-a", "caller-b"})


@pytest.mark.parametrize(
    "settings",
    [
        {"TOKENVALIDATION__ALLOWEDCALLERS": "TRUSTED-CALLER"},
        {
            "TOKENVALIDATION__ALLOWED_CALLERS__0": "TRUSTED-CALLER",
            "TOKENVALIDATION__ALLOWED_CALLERS__1": "trusted-caller",
        },
    ],
)
def test_environment_allowed_callers_bind_scalar_and_indexed_values(settings):
    policy = TokenValidationConfig.from_config(load_configuration_from_env(settings))

    assert policy.allowed_callers == frozenset({"trusted-caller"})


@pytest.mark.parametrize("value", [42, {"caller": "trusted"}, ["trusted", 42]])
def test_allowed_callers_binding_rejects_invalid_types(value):
    with pytest.raises(ValueError, match="Invalid type for allowed_callers"):
        TokenValidationConfig.from_config(_root(allowed_callers=value))


@pytest.mark.parametrize(
    "values, expected",
    [
        (["explicit-client"], ["explicit-client"]),
        ("explicit-client", ["explicit-client"]),
        ("explicit-client other-client", ["explicit-client", "other-client"]),
        ("explicit-client, other-client", ["explicit-client", "other-client"]),
    ],
)
def test_explicit_policy_overrides_connection_defaults(values, expected):
    policy = TokenValidationConfig.from_config(
        _root(audiences=values, tenant_id="explicit-tenant", anonymous_allowed=False)
    )
    assert policy.audiences == expected
    assert policy.validate_audience("EXPLICIT-CLIENT")
    assert not policy.validate_audience("service-client")
    assert not policy.validate_audience("mcs-client")
    assert policy.tenant_id == "explicit-tenant"
    assert policy.anonymous_allowed is False


@pytest.mark.parametrize("value", [None, [], "", "   "])
def test_empty_audiences_use_connection_defaults(value):
    policy = TokenValidationConfig.from_config(_root(audiences=value))
    assert policy.audiences == ["service-client", "mcs-client"]
    assert policy.validate_audience("service-client")
    assert policy.validate_audience("mcs-client")


@pytest.mark.parametrize(
    "value", [{"0": "explicit-client"}, {"client": "explicit-client"}]
)
def test_unresolved_audience_mappings_are_rejected(value):
    with pytest.raises(ValueError, match="token_validation::audiences"):
        TokenValidationConfig.from_config(_root(audiences=value))


@pytest.mark.parametrize("audience", [None, "", [], ["mcs-client"], 123, {}])
def test_malformed_audiences_are_not_matched_or_routed(audience):
    policy = TokenValidationConfig.from_config(_root())
    assert policy.validate_audience(audience) is False
    assert policy.get_connection_settings(audience) is None


def test_legacy_configuration_preserves_explicit_issuer_policy():
    legacy = AgentAuthConfiguration(
        client_id="legacy-client",
        tenant_id="legacy-tenant",
        anonymous_allowed=True,
        validate_issuer=True,
        issuers=["https://custom.example.com/"],
    )
    policy = JwtTokenValidator(legacy).config
    assert policy.audiences == ["legacy-client"]
    assert policy.tenant_id == "legacy-tenant"
    assert policy.anonymous_allowed is True
    assert policy.default_jwt_settings.validate_issuer is True
    assert policy.default_jwt_settings.issuers == ["https://custom.example.com/"]


@pytest.mark.parametrize(
    "indexed_scopes, expected",
    [
        ({"0": "resource/.default"}, ["resource/.default"]),
        (
            {"10": "scope-10", "2": "scope-2", "0": "scope-0"},
            ["scope-0", "scope-2", "scope-10"],
        ),
    ],
)
def test_legacy_environment_scopes_bind_without_mutating_configuration(
    indexed_scopes, expected
):
    env = {
        "CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTID": "legacy-client",
        "CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CONNECTIONNAME": (
            "SERVICE_CONNECTION"
        ),
        **{
            f"CONNECTIONS__SERVICE_CONNECTION__SETTINGS__SCOPES__{index}": scope
            for index, scope in indexed_scopes.items()
        },
    }
    loaded = load_configuration_from_env(env)
    raw_scopes = loaded["CONNECTIONS"]["SERVICE_CONNECTION"]["SETTINGS"]["SCOPES"]
    legacy = AgentAuthConfiguration(
        **loaded["CONNECTIONS"]["SERVICE_CONNECTION"]["SETTINGS"]
    )

    policy = JwtTokenValidator(legacy).config

    assert policy.default_jwt_settings.scopes == expected
    assert policy.connections["SERVICE_CONNECTION"].scopes == expected
    assert legacy.SCOPES is raw_scopes
    assert raw_scopes == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("audiences", [["explicit-client"], "explicit-client"])
async def test_configuration_based_validator_checks_signature_and_explicit_audience(
    monkeypatch,
    audiences,
):
    private_key, public_key = generate_rsa_keypair()
    validator = JwtTokenValidator(_root(audiences=audiences))
    uris = []

    async def get_signing_key(uri, header):
        uris.append(uri)
        return public_key

    monkeypatch.setattr(
        validator._jwk_client_manager, "get_signing_key", get_signing_key
    )
    token = make_signed_jwt(private_key, {"aud": "explicit-client"})
    assert (await validator.validate_token(token)).claims["aud"] == "explicit-client"
    assert uris == [
        "https://login.microsoftonline.com/service-tenant/discovery/v2.0/keys"
    ]
    for rejected_audience in ["service-client", "mcs-client"]:
        with pytest.raises(ValueError, match="Invalid audience"):
            await validator.validate_token(
                make_signed_jwt(private_key, {"aud": rejected_audience})
            )


@pytest.mark.asyncio
async def test_empty_configuration_rejects_tokens_without_jwks_lookup(monkeypatch):
    private_key, _ = generate_rsa_keypair()
    validator = JwtTokenValidator(Configuration())

    async def unexpected_lookup(uri, header):
        pytest.fail("A configuration without routing settings must not fetch keys")

    monkeypatch.setattr(
        validator._jwk_client_manager, "get_signing_key", unexpected_lookup
    )
    with pytest.raises(ValueError, match="Invalid audience"):
        await validator.validate_token(make_signed_jwt(private_key, {"aud": "client"}))


@pytest.mark.parametrize(
    "audience_config, expected",
    [
        (
            {
                "TOKENVALIDATION__AUDIENCES__10": "client-10",
                "TOKENVALIDATION__AUDIENCES__2": "client-2",
            },
            ["client-2", "client-10"],
        ),
        ({"TOKENVALIDATION__AUDIENCES": "restricted-client"}, ["restricted-client"]),
    ],
)
def test_normalized_environment_policy_overrides_service_defaults(
    audience_config, expected
):
    config = load_configuration_from_env(
        {
            **audience_config,
            "TOKENVALIDATION__TENANTID": "explicit-tenant",
            "TOKENVALIDATION__ANONYMOUSALLOWED": "false",
            "CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTID": "service-client",
            "CONNECTIONS__SERVICE_CONNECTION__SETTINGS__ANONYMOUSALLOWED": "true",
        }
    )
    policy = TokenValidationConfig.from_config(config)
    assert policy.audiences == expected
    assert not policy.validate_audience("service-client")
    assert policy.tenant_id == "explicit-tenant"
    assert policy.anonymous_allowed is False
    assert policy.default_jwt_settings.anonymous_allowed is True


def test_no_service_connection_has_no_default_route_or_inherited_anonymous_access():
    config = _root()
    del config["connections"]["SERVICE_CONNECTION"]
    config["connections"]["MCS"]["settings"]["anonymous_allowed"] = True
    policy = TokenValidationConfig.from_config(config)
    assert policy.audiences == ["mcs-client"]
    assert policy.tenant_id is None
    assert policy.anonymous_allowed is False
    assert policy.default_jwt_settings is None
    assert policy.get_connection_settings("mcs-client") is policy.connections["MCS"]
    assert policy.get_connection_settings("unknown") is None


@pytest.mark.parametrize(
    "config, path, error_type",
    [
        ({"token_validation": "invalid"}, "token_validation", TypeError),
        (
            {"token_validation": {"anonymous_allowed": "invalid"}},
            "token_validation::anonymous_allowed",
            ValueError,
        ),
    ],
)
def test_invalid_configuration_reports_full_path(config, path, error_type):
    with pytest.raises(error_type) as error:
        TokenValidationConfig.from_config(create_configuration(config, is_root=True))
    assert path in str(error.value)
    assert "invalid" not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("with_connection", [False, True])
async def test_missing_routing_settings_reject_before_fetching_keys(
    monkeypatch, with_connection
):
    config = create_configuration(
        dict(token_validation={"audiences": ["explicit-client"]}), is_root=True
    )
    if with_connection:
        config["connections"] = {"MCS": {"settings": {"client_id": "mcs-client"}}}
    validator = JwtTokenValidator(config)
    assert validator.config.validate_audience("explicit-client")
    private_key, _ = generate_rsa_keypair()

    async def unexpected_lookup(uri, header):
        pytest.fail("An unmatched audience without a default route must not fetch keys")

    monkeypatch.setattr(
        validator._jwk_client_manager, "get_signing_key", unexpected_lookup
    )
    with pytest.raises(ValueError, match="Invalid audience"):
        await validator.validate_token(
            make_signed_jwt(private_key, {"aud": "explicit-client"})
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cloud, issuer_cloud, validate_issuer, mismatch_tid, accepted",
    [
        ("com", "com", True, False, True),
        ("us", "us", True, False, True),
        ("us", "com", True, False, False),
        ("com", "com", True, True, False),
        ("com", "com", False, True, False),
    ],
)
async def test_configuration_path_routes_and_validates_matched_connection(
    monkeypatch, cloud, issuer_cloud, validate_issuer, mismatch_tid, accepted
):
    service_tenant = "11111111-1111-1111-1111-111111111111"
    matched_tenant = "22222222-2222-2222-2222-222222222222"
    config = _root()
    config["connections"]["SERVICE_CONNECTION"]["settings"].update(
        tenant_id=service_tenant, validate_issuer=True
    )
    config["connections"]["MCS"]["settings"].update(
        tenant_id=matched_tenant,
        authority=f"https://login.microsoftonline.{cloud}",
        validate_issuer=validate_issuer,
    )
    validator = JwtTokenValidator(config)
    private_key, public_key = generate_rsa_keypair()
    uris = []

    async def get_signing_key(uri, header):
        uris.append(uri)
        return public_key

    monkeypatch.setattr(
        validator._jwk_client_manager, "get_signing_key", get_signing_key
    )
    token = make_signed_jwt(
        private_key,
        {
            "aud": "MCS-CLIENT",
            "iss": f"https://login.microsoftonline.{issuer_cloud}/{matched_tenant}/v2.0",
            "tid": service_tenant if mismatch_tid else matched_tenant,
        },
    )
    if accepted:
        identity = await validator.validate_token(token)
        assert identity.claims["aud"] == "MCS-CLIENT"
        assert identity.allow_anonymous is False
    else:
        with pytest.raises(ValueError, match="Invalid issuer"):
            await validator.validate_token(token)
    expected_tenant = matched_tenant if cloud == "us" else service_tenant
    assert uris == [
        f"https://login.microsoftonline.{cloud}/{expected_tenant}/discovery/v2.0/keys"
    ]
