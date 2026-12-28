# Microsoft 365 Agents SDK for Python - Release Notes v1.12.0

**Release Date:** Unreleased
**Previous Version:** 1.11.0 (Released 2026-12-15)

## Bug Fixes

- **Temporary State Registration**: Fixed `TurnState` constructor, `add()`, and `with_storage()` to use supplied `TempState` instances consistently for unqualified, `temp`, and `TempState` scope lookups (#685).

# Microsoft 365 Agents SDK for Python - Release Notes v1.11.0

**Release Date:** 2026-12-15
**Previous Version:** 1.10.0 (Released 2026-11-19)

## Major Features & Enhancements

- **Inbound Caller Authorization**: Added optional `TokenValidationConfig.allowed_callers` with case-insensitive matching of verified `azp`/`appid` claims. Empty/default policies remain unrestricted; public/government Bot Framework issuers are exempt (#677).
- **Outbound Host Validator Configuration**: Added `OutboundHostValidator.from_config()` to bind settings from dictionaries or `Configuration` (#655).
- **Loopback HTTP Opt-In**: Added the default-off `allow_http_for_loopback` setting (`AllowHttpForLoopback` in configuration) to permit HTTP requests to allowlisted loopback hosts when `allow_private_network_addresses` is also enabled (#655).
- **Channel Service Host Validation**: Apply configured outbound host policies to proactive conversation creation and continuation, plus connector and user-token HTTP requests, including redirects and resolved addresses. Restrictions remain opt-in (#674).

## Breaking Changes

- **Proactive Validation**: Proactive delivery now requires an authenticated identity with an incoming audience (`aud` or `appid`) and complete continuation references. Invalid requests are rejected before creating clients or running callbacks (#674).
- **Default Allowed Hosts**: Removed `sharepoint.com` and `blob.core.windows.net` from the default outbound allowlist. When validation is enabled, explicitly allow the tenant/account hosts needed for downloads (#679).

## Bug Fixes

- **M365 Attachment Credentials**: Download preauthorized HTTPS `content.downloadUrl` attachments without acquiring or sending bearer tokens. Authenticated `content_url` downloads acquire a token lazily and reuse it within the batch; anonymous and inline attachments no longer require an identity or token provider (#676).
- **Empty Attachments**: Fixed `M365AttachmentDownloader` raising an error when the activity omits its attachments (#676).
- **Service URL Binding**: Compare scheme, host, and effective port between the verified JWT `serviceurl` claim and Activity service URL; reject mismatches when outbound validation is enabled (#655).
- **Outbound Host Validator Configuration**: Configured hosts now enable validation when `Enabled` is omitted, matching direct construction. Explicit `Enabled: false` remains respected (#678).
- **Agentic Authentication**: Reject anonymous identities before resolving agentic token providers (#678).

## Samples

- **Extended Configuration Templates**: Added `extended_env.TEMPLATE` to the app-style, handling-attachments, and proactive samples, with explicit outbound-validator wiring and caller authorization settings.
- **Proactive Sample Cleanup**: Removed the duplicate app-style proactive echo agent and unused proactive environment settings; documented the dedicated sample's configuration, stored references, and notification endpoint.
- **Copilot Studio Bridge**: Fixed custom environment configuration loading, MCS logout, callback typing, and missing-text handling; clarified how the hosted bridge differs from the standalone console client.
- **Attachment Documentation**: Clarified incoming downloads versus outgoing attachment URLs and the scope of outbound host validation.

## Configuration

The following FastAPI example demonstrates the new configuration system, with a
focus on `OutboundHostValidator` and JWT validation settings. The snippets are
consecutive parts of one file. Once a component has bound its settings, later
configuration changes do not automatically update that instance.

### JWT Middleware

```python
from fastapi import FastAPI, Request

from microsoft_agents.activity import load_configuration_from_env
from microsoft_agents.authentication.msal import MsalConnectionManager
from microsoft_agents.hosting.core import (
    AgentApplication,
    MemoryStorage,
    OutboundHostValidator,
)
from microsoft_agents.hosting.core.app import AttachmentDownloader
from microsoft_agents.hosting.fastapi import (
    CloudAdapter,
    JwtAuthorizationMiddleware,
    start_agent_process,
)

# load_configuration_from_env accepts a dict or os.environ and returns
# an application-root Configuration compatible with the SDK components.
config = load_configuration_from_env({
    "Connections": {
        "SERVICE_CONNECTION": {
            "Settings": {
                "ClientId": "<agent-client-id>",
                "ClientSecret": "<client-secret>",
                "TenantId": "<tenant-id>",
            },
        },
    },
    "TokenValidation": {
        "AnonymousAllowed": False,
        "AllowedCallers": ["<trusted-caller-client-id>"],
    },
})

app = FastAPI()
app.state.agent_configuration = config
app.add_middleware(JwtAuthorizationMiddleware)
```

The middleware applies to all HTTP routes. `AllowedCallers` restricts Entra
calling application IDs after JWT validation; `"*"` leaves callers unrestricted
without disabling JWT validation. The service connection's `ClientId` supplies
the accepted audience by default.

### Outbound Validation and Attachment Downloads

```python
config["OutboundHostValidator"] = {
    "Enabled": True,
    "IncludeDefaultMicrosoftHosts": True,
    "AllowPrivateNetworkAddresses": False,
    "AllowHttpForLoopback": False,
    "Hosts": ["files.example.com"],
}

connections = MsalConnectionManager(config=config)
host_validator = OutboundHostValidator.from_config(config)
adapter = CloudAdapter(
    connection_manager=connections,
    host_validator=host_validator,
)
attachment_downloader = AttachmentDownloader(host_validator=host_validator)

agent = AgentApplication(
    connection_manager=connections,
    storage=MemoryStorage(),
    file_downloaders=[attachment_downloader],
)


@app.post("/api/messages")
async def messages(request: Request):
    return await start_agent_process(request, agent, adapter)
```


---

# Microsoft 365 Agents SDK for Python - Release Notes v1.10.0

**Release Date:** 2026-11-19
**Previous Version:** 1.9.0 (Released 2026-10-19)

## Breaking Changes

- **Python Support**: Python 3.10 is no longer supported. Upgrade to Python 3.11 or later before updating the SDK (#640).

## Configuration

Added `microsoft_agents.activity.config.Configuration` for typed reads, nested sections, wildcard collection, and settings binding from ordinary dictionaries (#636, #649, #653).

Previously, each component parsed its own settings from raw dictionaries or `AgentAuthConfiguration`, with inconsistent key matching and type conversion. `Configuration` gives every component one consistent way to read settings, closer to .NET's `IConfiguration`.

```python
from microsoft_agents.activity.config import Configuration, ignore_case, wildcard

config = Configuration({
    "services": {"graph": {"timeout": "30"}, "search": {"timeout": "10"}},
    "enabled": "false",
    "scopes": "User.Read, Mail.Read",
})
graph = config.get_section(["services", "graph"])  # Scoped settings and error paths.
graph.get_int("timeout")  # 30; stored value stays "30".
config.get_bool("enabled")  # False, unlike bool("false").
config.get_bool(ignore_case("ENABLED"))  # False; matches "enabled" regardless of case.
config.get_int("retries", default=3)  # 3 for a missing setting.
config.get_scopes("scopes")  # ["User.Read", "Mail.Read"].
config.collect(["services", wildcard(), "timeout"])  # ["30", "10"], in order.
config.collect(ignore_case("SERVICES", wildcard(), "Timeout"))  # ["30", "10"]; mixed rules.
```

Direct key lookup is case-sensitive; use lists of segments for nested paths, `ignore_case()` for case-insensitive matching, and `wildcard()` (not the literal `"*"`) to collect dictionary entries. Invalid nonempty typed values raise even when a default is supplied.

`ignore_case()` and `wildcard()` build an internal `_Path` whose segments carry their own matching rules, whereas string and list keys always match exactly; create paths through these helpers rather than constructing `_Path` directly.

Use `load_configuration_from_env(os.environ)` to expand environment-style names and prepare application-root configuration. Reuse that object with `MsalConnectionManager(config=config)` and `Authorization(storage, connections, config=config)`, or bind individual settings through their `from_config()` methods.

## Major Features & Enhancements

- **Application Options Configuration**: Added `ApplicationOptions.from_config()` to bind scoped settings or the application-root `AgentApplication` section. Pass the resulting options to `AgentApplication(options=...)` to use nested settings; constructor keyword arguments continue to read only top-level options for backward compatibility (#656).
- **Teams API Dependency**: Updated `microsoft-agents-hosting-msteams` to use `microsoft-teams-api` 2.2.0, including HTTPX2 transport, nullable meeting join URLs, and typed chat, reply-chain, and source channel data (#657).
- **JWT Authorization Configuration**: Added `ConnectionSettingsBase`, `JwtConnectionSettings`, and `TokenValidationConfig` to bind inbound JWT policies from application configuration, including explicit audiences, tenant and anonymous-access overrides, and per-connection issuer settings. Retained legacy `AgentAuthConfiguration` support and added application-scoped validator caching without changing `Connections` or `ConnectionManager` (#638).
- **Explicit JWT Audience Lists**: Scalar and delimited audience strings now bind as explicit allow-lists instead of falling back to all configured connection client IDs. Missing or empty audiences continue to use connection defaults (#638).
- **Connection Configuration**: Added `Configuration`-based initialization to `ConnectionManager` and `MsalConnectionManager`, with typed audience/service-URL routing maps supporting lists and named mappings. Consolidated shared connection APIs under `authorization.connections` while retaining legacy package-level imports and constructor inputs (#642).
- **Typed Authentication Provider Settings**: Added `MsalConnectionSettings` and migrated `SidecarConnectionSettings` to derive from `ConnectionSettingsBase`. MSAL and Entra sidecar providers now accept bound settings or `Configuration` and expose typed settings through `.config`, while retaining legacy `AgentAuthConfiguration` inputs and existing environment-variable names (#642).
- **Typed User Authorization Configuration**: Added `AuthorizationConfig` and `AuthHandlerConfig` for application sign-in options and individual OAuth handlers. `Authorization` accepts configuration through `config=` and supports explicit handler lists or dictionaries (#644, #649).
- **Shared Configuration API**: Added a dictionary-backed `Configuration` API with nested path and alias lookup, typed getters, wildcard collection, configurable settings binding, and mapping/default resolution with indexed-list normalization. Retained the existing `load_configuration_from_env()` return contract (#636, #649, #653).

## Deprecation

- **Legacy Configuration Entry Points**: Prefer explicit `config=` arguments over unpacked configuration keyword arguments in connection managers and `Authorization`. Prefer typed provider `.config` settings over legacy `.configuration` access, and `AuthHandlerConfig` over the deprecated `AuthHandler` constructor. Legacy entry points remain available with deprecation warnings (#642, #644, #649).

## Bug Fixes

- **Channel Service Client Cleanup**: Fixed unclosed connector and user-token clients when conversation creation fails or is cancelled, or when client initialization fails during proactive or incoming activity processing (#651).

---

# Microsoft 365 Agents SDK for Python - Release Notes v1.9.0

**Release Date:** 2026-10-19
**Previous Version:** 1.8.0 (Released 2026-10-01)

## Slack

- **Slack-Aware Turn Context**: Added `SlackTurnContext`, `SlackActivity`, and `SlackRouteHandler` so Slack handlers receive a typed context with direct access to Slack channel data and the per-turn API client (#624).
- **Route Decorators**: Added typed `SlackAgentExtension.message()` and `.event()` decorators. Deprecated `on_message()` and `on_event()` while retaining them as backward-compatible aliases (#624, #627).
- **Slack-Scoped Application Route Hooks**: Added `SlackAgentExtension.conversation_update()`, `.members_added()`, `.members_removed()`, and `.installation_update()`, which delegate to the matching `AgentApplication` hooks filtered to the Slack channel (#627).
- **Typed Model Lookups**: Added a `type_` parameter and typed overloads to `SlackModel.get()` for converting and validating nested values with Pydantic (#624).

## Major Features & Enhancements

- **Outbound Host Validation Hardening**: Enhanced `OutboundHostValidator` with HTTPS-only URL enforcement, DNS resolution validation for public and optionally private network addresses, and an SSRF-aware `aiohttp` connector that validates resolved IPv4 and IPv6 addresses before connecting (#621).
- **Channel-Aware Route Selectors**: Added reusable route selectors, optional `channel_id` filtering to `AgentApplication` route hooks, and Teams-channel scoping for direct `TeamsAgentExtension` routes (#626).
- **New Application Route Hooks**: Added `AgentApplication.event()`, `.invoke()`, `.installation_update()`, `.members_added()`, `.members_removed()`, `.end_of_conversation()`, `.message_reaction_added()`, and `.message_reactions_removed()`; `message()`, `event()`, and `invoke()` accept a string, regex, or list selector, and match everything at `RouteRank.LAST` when the selector is omitted. Added Teams-scoped `TeamsAgentExtension.installation_update()` and `.end_of_conversation()`, plus the Slack-scoped hooks listed above (#627).
- **Copilot Studio Endpoint Discovery**: Added automatic discovery, validation, and caching of conversation operation URLs for published agents without a `direct_connect_url`, while retaining legacy routing for prebuilt agents and explicit URL overrides (#630).

## Deprecation

- **Attachment Downloader HTTP Configuration**: Replaced custom `client_factory` injection with `client_session_kwargs`; the deprecated `client_factory` parameter is ignored. This ensures attachment requests always use the validator-managed middleware and connector, preventing custom client sessions from bypassing hostname allowlists, redirect validation, or resolved-address checks while still allowing supported `aiohttp.ClientSession` options to be configured (#621).

## Bug Fixes

- **Connector User-Agent Headers**: Added the SDK `User-Agent` header to `MCSConnectorClient` and ensured `ConnectorClient`, `TeamsConnectorClient`, and `UserTokenClient` apply it to caller-provided `ClientSession` instances (#618).
- **Teams Meeting Event Models**: Fixed meeting start and end routes to use `MeetingStartEventValue` and `MeetingEndEventValue`, respectively, instead of `MeetingDetails`, ensuring handlers receive correctly typed event data (#619).
- **Streaming Feedback and AI Labels**: Fixed Teams feedback-loop buttons by placing feedback metadata in the final message's `channelData`, and ensured the AI-generated label is emitted even when there are no citations (#592).

---

# Microsoft 365 Agents SDK for Python - Release Notes v1.8.0

**Release Date:** 2026-10-01
**Previous Version:** 1.7.0 (Released 2026-09-17)

## Major Features & Enhancements

- **Attachment Downloaders**: Added `AttachmentDownloader` and `M365AttachmentDownloader` for downloading standard, Microsoft Teams, and Microsoft 365 Copilot attachments into `TurnState.temp.input_files`.
- **Teams API Dependency**: Updated `microsoft-agents-hosting-msteams` to use `microsoft-teams-api` 2.1.0
- **Teams API Client Performance**: Reused a cached SSL context when constructing per-turn Teams API clients, reducing repeated CA certificate loading and client initialization overhead

## Developer Experience

- **Targeted Reply Prompt Previews**: Added automatic prompt-preview metadata when replying to inbound targeted activities, along with helpers for detecting targeted recipients and reading `TargetedMessageInfo`
- **Teams Quoted Replies**: Added `TeamsActivity.add_quoted_reply()` for creating quoted replies and `get_quoted_messages()` for reading quoted-message metadata, with typed `QuotedReply` and `QuotedReplyData` models
- **Targeted Activity Sending**: Improved `TeamsTurnContext.send_targeted_activity()` to accept text or an activity plus a recipient ID or `ChannelAccount`, preserve the intended recipient when applying conversation references, and send the Teams `isTargetedActivity=true` connector parameter

## Samples

- **Teams Conversation Agent Sample**: Expanded the sample and package documentation with targeted activity and quoted reply examples
- **Handling Attachments Sample**: Added a sample demonstrating incoming attachment downloads, inline and internet-hosted attachments, and Teams attachment uploads.

## Bug Fixes

- **Client Citation Deserialization**: Fixed deserialization of citations containing `@id` values

## Developer Experience

- **`AgentApplication` Adapter Ownership Deprecation**: Deprecated the notion that an `AgentApplication` owns a single adapter. Applications no longer need to be initialized with an adapter; instead, operations such as conversation continuations and long-running calls use the adapter from the current `TurnContext`. This decouples `AgentApplication` from adapter initialization.
- **Request ID Propagation**: Added `request_id` to `Activity` and `ConversationReference`, with automatic generation for incoming HTTP requests and propagation through conversation references and continuation activities for end-to-end request tracing (#591)

## Breaking Changes

- **Deprecated API Removal**: Removed the deprecated `BasicCard` and `MediaCard` types, `ClaimsIdentity.is_authenticated`, `AgentApplication.parse_env_vars_configuration`, and the `CardFactory.ContentTypes` alias (#603)

---

# Microsoft 365 Agents SDK for Python - Release Notes v1.7.0

**Release Date:** 2026-09-17
**Previous Version:** 1.5.0 (Released 2026-08-26)

## Major Features & Enhancements

- **Certificate Subject Name Authentication**: Added a `SendX5C` flag to support certificate-based authentication (#576)

## New Models & APIs

- **MSAL Token Credential**: Added `MsalTokenCredential`, an Azure Core-compatible asynchronous token credential backed by MSAL, for authenticating Azure SDK clients that accept an `AsyncTokenCredential` (#565)
- **Authorization Token Credentials**: Added `AsyncTokenCredential` access through `AccessTokenProviderBase` and `Authorization`, including user-token refresh and exchange flows (#568)
- **Channel Feature Support Helpers**: Added `Channels` helper methods (e.g. `supports_card_actions`, `supports_suggested_actions`, `supports_video_card`, `supports_receipt_card`, `supports_thumbnail_card`, `supports_audio_card`, `supports_animation_card`, `supports_create_conversation`, `supports_update_activity`, `supports_delete_activity`) for checking per-channel feature support, accepting `Channels`, `ChannelId`, and plain string inputs (#580)

## Bug Fixes

- **Typing Indicator on Update/Delete**: Fixed the typing indicator re-appearing in Teams clients after the finalized streaming activity was updated or deleted post-`end_stream()` (#570)

## Developer Experience

- **`AgentAuthConfiguration` Keyword-Only Arguments**: Made `cert_pfx_file`, `connection_name`, and `federated_client_id`, and other arguments keyword-only in `AgentAuthConfiguration.__init__` to clarify usage and prevent accidental misuse (#578)

---

# Microsoft 365 Agents SDK for Python - Release Notes v1.5.0

**Release Date:** 2026-08-26
**Previous Version:** 1.4.0 (Released 2026-08-18)

## Major Features & Enhancements

- **Testing Package**: Added the new `microsoft-agents-testing` package with an in-memory `TestAdapter`, fluent `TestFlow` conversation assertions, and `MockUserTokenClient` support for testing OAuth and token-exchange flows without external services (#503)
- **Outbound Host Validation**: Added the shared `OutboundHostValidator` with configurable host-suffix allowlists and default Microsoft service hosts, and integrated it with the aiohttp and FastAPI adapters to help prevent SSRF attacks (#543)
- **Proactive Trace Linking**: Added OpenTelemetry span links that preserve trace correlation across stored proactive conversations and later continue, create-conversation, and send-activity operations (#534)

## New Models & APIs

- **`StreamInfo` Compatibility**: Added serialization and deserialization behavior compatible with the .NET SDK for reliable cross-SDK streaming round trips (#561)

## Bug Fixes

- **Streaming Reliability**: Improved streaming timeout handling and keep-alive behavior to prevent premature timeout failures (#560)
- **Expect Replies Handling**: Moved expect-replies response handling into the adapter layer, fixing typing-indicator behavior and response aggregation (#556)

## Developer Experience

- **Authentication Configuration Validation**: Added validation for certificate, federated credential, and workload identity authentication settings (#551)
- **Configuration Loading**: Expanded `load_configuration_from_env` to accept any mapping type (#552)
- **Zero-Code OpenTelemetry Sample**: Added a sample that uses the OpenTelemetry Python distro, environment-based auto-instrumentation, OTLP export to the Aspire Dashboard, and a custom sampler that drops typing-indicator spans without configuring telemetry in application code (#503)
- **GitHub Actions Security**: Pinned GitHub Actions to full-length commit SHAs and updated action dependencies (#546, #548, #553)

## Documentation

- **Release Notes Formatting**: Standardized release-note heading formatting (#557)

---

# Microsoft 365 Agents SDK for Python - Release Notes v1.4.0

**Release Date:** 2026-08-18
**Previous Version:** 1.3.0 (Released 2026-07-30)

## Major Features & Enhancements

- **Workload Identity Authentication**: Added support for Workload Identity authentication using federated token files (#519)
- **Entra JWT Issuer Validation**: Added tenant ID cross-checking for Entra issuer claims and support for configuring issuer lists through environment variables (#515)
- **Adaptive Card Routing**: Added decorator-based handlers for Adaptive Card `Action.Submit`, `Action.Execute`, and `Data.Query` activities, including verb and dataset matching (#518)

## New Models & APIs

- **Known Entity Deserialization**: Automatically deserialize raw entity JSON into known derived `Entity` classes while preserving unknown entity types (#544)
- **Regionalized User Token Clients**: Added `CloudAdapter` configuration for the token service endpoint used when creating `UserTokenClient` instances (#513)
- **ClaimsIdentity Anonymous State**: Added `ClaimsIdentity.allow_anonymous` and deprecated `ClaimsIdentity.is_authenticated` (#540)

## Bug Fixes

- **Mention Removal**: Prevented `AgentApplication._remove_mentions` from replacing `Activity.text` when its value is `None` (#541)
- **OAuth Flow Storage**: Avoided redundant writes when cached flow state is unchanged (#528)
- **Connector Error Handling**: Standardized HTTP response error handling for `ConnectorClient` and `UserTokenClient` (#512)
- **Sensitive Logging**: Removed sensitive information from authentication and OAuth flow logs (#530)

## Developer Experience

- **Typing Support**: Included `py.typed` files in package builds and increased the minimum supported `setuptools` version (#527)
- **Telemetry**: Added `Activity.name` to the `AppOnTurn` span (#516)
- **Teams Package Deprecation**: Added an import-time deprecation warning for `microsoft-agents-hosting-teams` (#517)
- **HTTP Adapter Maintenance**: Refined shared HTTP adapter behavior (#514)
- **Conversation References**: Improved continuation activity construction from `ConversationReference` (#529)
- **Test Reliability**: Fixed optional Teams package unit tests (#520)

## Documentation

- **Configuration Guidance**: Added configuration update information to the changelog (#521)

---

# Microsoft 365 Agents SDK for Python - Release Notes v1.3.0

**Release Date:** 2026-07-30
**Previous Version:** 1.2.0 (Released 2026-07-17)

This release focuses on API ergonomics and developer experience, adding agentic header propagation, fluent activity/card builders, type-based `TurnContext.services` , and app-based Graph client factories. It also refines authentication and storage interfaces, refactors JWT auth middleware, and includes broad typing, logging, and tooling improvements.

> [!NOTE]
> Use `microsoft-agents-hosting-msteams` for new Teams agents.
> `microsoft-agents-hosting-msteams` is the current, first-class Teams hosting package. It provides typed, decorator-based routing via `TeamsAgentExtension` and `TeamsTurnContext`, dedicated route namespaces for Teams invoke and event activities, and direct access to Teams API clients from your handlers — the same modern, `AgentApplication`-centric programming model used across the rest of the SDK.
> The older `microsoft-agents-hosting-teams` package (built around `TeamsActivityHandler` and `TeamsInfo`) is retained only for backward compatibility with existing agents. It is not receiving new features, and new development should migrate to `microsoft-agents-hosting-msteams`.

> [!IMPORTANT]
> `TurnContext.services` has been repurposed, and `TurnContext.has()`, `TurnContext.get()`, and `TurnContext.set()` have been removed to align with this change

## Major Features & Enhancements

- **Agentic Header Propagation**: Added a new `header_propagation` module with an agentic header provider that forwards headers on outbound requests, preserving request context across hops (#506)
- **Fluent Activity Builders and Card Base Class**: Added fluent builders for constructing activities, a `Card` base class, and `AdaptiveCardCard` to make building rich activities and cards easier (#495)
- **TurnContext Services**: Added `TurnContext.services` with generic, type-based keying and retrieval so handlers can register and resolve per-turn services without stringly-typed keys (#491)
- **App-Based Graph Client Factories**: Added factory methods for app-based Graph clients in the Teams hosting library, with an accompanying `graph-clients` sample (#481)
- **UserTokenClientBase Interface Expansion**: Expanded `UserTokenClientBase` to hide the need to access lower-level `UserToken` and `AgentSignIn` instances (#501)
- **Token Provider From Activity**: Added `get_token_provider_from_activity` to `Connections` and `ConnectionManager` (#500)

## New Models & APIs

- **AccessTokenProviderBase Improvements**: Improved the `AccessTokenProviderBase` interface for clearer token acquisition (#494)
- **Storage Provider Signatures**: Improved method signatures and typing annotations across storage providers (#498)
- **ChannelServiceRoutes Handler Results**: Improved treatment of handler results in `ChannelServiceRoutes` (#462)
- **Citation Icon Alignment**: Aligned `ClientCitationIconName` with the Teams "Add citations" documentation (#387)

## Bug Fixes

- **PowerPlatformEnvironment**: `PowerPlatformEnvironment.get_endpoint_suffix` now raises an exception on failure instead of returning it (#489)
- **Linting**: Fixed linting issues in `hosting/core/app` (#488)

## Developer Experience

- **JWT Auth Middleware Refactor**: Refactored the JWT authorization middleware and added FastAPI JWT authorization middleware coverage (#497)
- **Startup Logging**: Added startup configuration logging of connections and the connections map (#474)
- **TurnContext Improvements**: TurnContext middleware improvements and annotation corrections, plus removal of the `_ChannelIdFieldMixin` (#487, #490)
- **Hosting Request Adapter Deduplication**: Deduplicated hosting request adapter code across web framework integrations (#499)
- **Typing and API Consistency**: Type annotations and API consistency tweaks throughout the codebase (#493)
- **Tooling**: Updated the black version for pre-commit (#496)

---

# Microsoft 365 Agents SDK for Python - Release Notes v1.2.0

**Release Date:** 2026-07-17
**Previous Version:** 1.1.0 (Released 2026-06-19)

This release adds first-class Microsoft Teams hosting APIs and a credential-free Entra ID authentication provider, while improving turn processing, OAuth token handling, streaming responses, and async runtime behavior.

## Major Features & Enhancements

- **Teams Hosting Package**: Added the new `microsoft-agents-hosting-msteams` package for building Teams agents with typed, decorator-based routing. It introduces `TeamsAgentExtension`, `TeamsTurnContext`, route namespaces for Teams invoke and event activities, and Teams API client access from handlers (#434)
- **Entra Auth Sidecar Package**: Added the new `microsoft-agents-authentication-entra-auth-sidecar` package for credential-free Entra ID Agent ID authentication through the Microsoft Entra ID Agent Container sidecar. It includes `SidecarAuth`, `SidecarHttpClient`, `SidecarConnectionSettings`, in-memory token caching, transient retry handling, and SSRF-safe sidecar URL validation (#424)
- **AgentApplication Lifecycle Hooks**: Added `before_turn` and `after_turn` hooks for app-level logic around route execution without requiring full middleware. Hooks can short-circuit processing, participate in state saving, and support scenarios such as app-level guards, telemetry enrichment, and turn cleanup (#431)
- **AgentApplication Routing and Connections**: Improved route registration and exposed `AgentApplication.connection_manager` for code that needs access to configured connections (#429, #432)
- **Detached SSO Token Exchange**: Teams SSO token exchange invoke activities are now handled independently from regular route dispatch, reducing duplicate route logic and making SSO callbacks more reliable (#469)

## New Models & APIs

- **StreamingResponse Attachments and Reset**: Added `StreamingResponse.add_attachment()` for final-message attachments and `StreamingResponse.reset()` for returning the helper to its initial state after a stream completes (#426)
- **Activity Method Type Handling**: Improved `Activity` helper methods for typed activity data and entity conversions, including support for the new `ActivityTreatment` entity type (#441)
- **Configuration Coercion Helpers**: Added shared boolean, integer, and float coercion helpers so environment-derived configuration values are interpreted consistently (#424)

## Bug Fixes

- **State Loading**: Removed duplicate `turn_state.load()` calls and corrected when state is loaded during `AgentApplication` initialization (#455, #460)
- **Middleware Pipeline**: Fixed `MiddlewareSet` registration and turn invocation so multiple middleware components are registered and invoked in order (#461)
- **Composite Channels**: Normalized composite channel IDs for all user token operations, improving OAuth behavior for Copilot Web and Teams channel IDs such as `msteams:copilot-web` (#457)
- **Teams Activity Hooks**: Fixed `TeamsActivityHandler` hook dispatch so Teams-specific handlers receive the required arguments (#450)
- **Concurrency**: Replaced runtime use of `threading.Lock` with `asyncio.Lock` in async execution paths to avoid blocking the event loop (#442)
- **Dependencies**: Removed the unused `azure-core` dependency from `microsoft-agents-hosting-core` (#467)

## Developer Experience

- **Logging**: Added color-coded log messages and simplified `ApplicationOptions` by removing the logger option in favor of standard module-level logging (#439, #443)
- **Samples and Documentation**: Fixed the FastAPI sample startup path and added missing dialogs package links to README release tables (#417, #458)

---

# Microsoft 365 Agents SDK for Python - Release Notes v1.1.0

**Release Date:** 2026-06-19
**Previous Version:** 1.0.0 (Released May 22, 2026)

## Major Features & Enhancements

- **Slack Hosting Package**: New `microsoft-agents-hosting-slack` package for building Slack agents — direct-to-Slack responses across the full Slack Web API surface, a typed `SlackChannelData` envelope with dot-notation access, a `SlackAgentExtension` for channel-scoped handlers, and a `SlackStream` helper for incremental streaming (#390)
- **IMDS Authentication**: Support for Azure Instance Metadata Service (IMDS) authentication in MSAL auth (#413)
- **MSAL Azure Region**: Configurable Azure region on MSAL config for regional token endpoints (#409)

## Bug Fixes

- **Agentic Conversation ID**: Sanitize conversation ID for agentic requests on the agents channel (#402)
- **Starlette Dependency**: Added explicit `starlette` dependency to pull in the fix for CVE-2026-48710 (#406)

## Developer Experience

- **Typing Annotations**: Updated typing annotations across the codebase (#418)

---

# Microsoft 365 Agents SDK for Python - Release Notes v1.0.0

**Release Date:** May 22, 2026
**Previous Version:** 0.9.1 (Released May 4, 2026)

## Major Features & Enhancements

- **Dialogs Library**: New `microsoft-agents-hosting-dialogs` package porting the BotFramework dialog system (WaterfallDialog, ComponentDialog, DialogSet, DialogContext) and prompts (TextPrompt, NumberPrompt, ChoicePrompt, ConfirmPrompt, DateTimePrompt, AttachmentPrompt, OAuthPrompt) to the new SDK (#378)
- **Teams Extension Updates**: `TeamsAgentExtension` and related types re-exported at the `microsoft_agents.hosting.teams` package root, integration with `microsoft-teams-api` 2.x Pydantic models, and new runnable samples for message extensions, task modules, and meeting events (#385)
- **Copilot Web OAuth Base-Channel Support**: New optional `force_base_channel` parameter on `Activity.get_conversation_reference()` and `_OAuthFlow.begin_flow()` so OAuth token exchange uses the base channel (e.g. `msteams`) when receiving composite channel IDs like `msteams:copilot-web` (#392)
- **Per-Channel Typing Indicator**: New `TypingChannelStrategy` and `TypingOptions` for configurable per-channel typing behavior, surfaced via `ApplicationOptions` and a streaming fix (#398)
- **Proactive Telemetry**: OpenTelemetry spans across all proactive operations (store, get, delete, send activity, continue, create conversation) with new `CONVERSATION_FOUND` and `MEMBERS_COUNT` attributes (#399)

## Developer Experience

- **API Reference Docstrings**: Docstrings updated from short-form to fully qualified object names for Learn API reference generation (#381)

---

# Microsoft 365 Agents SDK for Python - Release Notes v0.9.1

**Release Date:** 2026-05-04
**Previous Version:** 0.9.0 (Released 2026-04-15)

## Enhancements

- **Teams SSO Consent**: Support for the Teams SSO `Consent Required` flow (#380)
- **SuggestedActions Factory**: New factory for the `to` property of `SuggestedActions` (#370)

---

# Microsoft 365 Agents SDK for Python - Release Notes v0.9.0

**Release Date:** April 15, 2026
**Previous Version:** 0.8.0 (Released February 23, 2026)

## Major Features & Enhancements

- **OpenTelemetry Support**: Full distributed tracing and metrics support with traces spanning adapter, app, auth, OAuth, storage, and turn-context layers. Includes a new OTel sample and comprehensive test coverage (#341)
- **Proactive Messaging**: New `proactive` module in `AgentApplication` with `Conversation`, `ConversationBuilder`, and `ConversationReferenceBuilder` abstractions for initiating outbound conversations (#350)
- **FederatedCredentials Auth Type**: Support for Managed Identity with Federated Identity Credential (FIC) authentication type in MSAL auth (#353)
- **PFX Certificate Auth**: Support for PFX files in MSAL Certificate authentication type (#349)

## Bug Fixes

- **MCS Connector**: Fixed incorrect connector creation in `RestChannelServiceClientFactory` for MCS channels (#360)
- **FastAPI JWT Middleware**: Fixed parity with aiohttp by correcting async handling in JWT authorization middleware (#343)
- **OpenTelemetry Testing Utility**: Fixed `DeltaMetricReader` test utility (#362)

## Developer Experience

- **Streaming Consolidation**: Moved `StreamingResponse`, `Citation`, and `CitationUtil` from `hosting-aiohttp` and `hosting-fastapi` into `hosting-core`, eliminating duplication (#339)
- **PyJWKClient Caching**: Added thread-safe JWK client caching with a dedicated `JwkClientManager` class to reduce redundant token-key fetches (#338)
- **Connector Validation**: Improved response-data validation in `ConversationsOperations` methods with added test coverage (#317)

## Documentation

- **Packages Overview**: Added missing `microsoft-agents-hosting-fastapi` entry to the README packages overview (#346)

---

# Microsoft 365 Agents SDK for Python - Release Notes v0.8.0

**Release Date:** February 23, 2026
**Previous Version:** 0.7.0 (Released January 21, 2026)

## Major Features & Enhancements

- **Microsoft Copilot Studio (MCS) Connector**: Full MCS connector support with OAuth OBO token exchange, new `connector_user` role type, and `copilot_studio` channel enum value (#295)
- **Enhanced Multi-Tenant Authentication**: Dynamic MSAL client resolution with robust authority and tenant handling for multi-tenant scenarios. Updated MSAL version (#301, #307)
- **Integration Testing Framework Overhaul**: Replaced legacy data-driven test infrastructure with a modern scenario-based framework. Introduces `Scenario`, `ClientFactory`, and `AgentClient` abstractions; a fluent assertion API with per-item field-mismatch reporting; a new CLI with `env`, `chat`, `post`, and `scenario run` commands; and a `@pytest.mark.agent_test` plugin exposing agent internals as fixtures (#315)
- **Copilot Studio Client – DirectConnect URL Support**: Added `direct_connect_url` parameter to `ConnectionSettings` for simplified single-URL connection setup, bypassing environment-ID lookup. Includes automatic cloud-based token-audience resolution from the URL (#325)

## New Models & APIs

- **`StartRequest`**: Advanced conversation-start options with optional `locale` and `conversation_id` parameters (#325)
- **`SubscribeEvent` / `SubscribeRequest` / `SubscribeResponse`**: Models for real-time event streaming with SSE resumption support (#325)
- **`UserAgentHelper`**: Utility class that automatically injects SDK version and platform information into HTTP `User-Agent` headers (#325)
- **`ConnectionSettings.populate_from_environment()`**: Static method that loads `ConnectionSettings` from environment variables (#325)
- **`use_experimental_endpoint` / `enable_diagnostics`**: New `ConnectionSettings` flags for experimental endpoint capture and HTTP diagnostic logging (#325)

## Bug Fixes

- **FastAPI JWT Middleware**: Removed incorrect `await` from synchronous `get_anonymous_claims()` call in FastAPI JWT middleware (#299)

## Developer Experience

- **JWT Token Decode Demo**: New Adaptive Card integration demonstrating JWT token decode functionality (#307)

---

# Microsoft 365 Agents SDK for Python - Release Notes v0.7.0

**Release Date:** January 21, 2026
**Previous Version:** 0.6.1 (Released December 2, 2025)

## Enhancements

- **Authentication & Token Management**: Centralized token scope handling with new `get_token_scope` method in `ClaimsIdentity` for consistent scope determination across ChannelServiceAdapter and RestChannelServiceClientFactory (#290)
- **Storage Backend Improvements**: AsyncTokenCredential support for CosmosDB and Blob Storage configurations, with enhanced async resource cleanup and improved error handling (#283)
- **Copilot Studio Integration**: Configurable `aiohttp.ClientSession` creation through `ConnectionSettings.client_session_kwargs` parameter for custom HTTP client behavior (#278)
- **Configuration & Logging**: Log configuration support via `.env` file with new `configure_logging` function (#230)

## Documentation

- Installation instructions simplified by removing test PyPI references (#284)

---

# Microsoft 365 Agents SDK for Python - Release Notes v0.6.1

**Release Date:** December 2, 2025
**Previous Version:** 0.6.0 (Released November 18, 2025)

## Changes Documented

- **Build & Packaging**: Version file support via `VERSION.txt` with `MANIFEST.in` inclusion (#261, #263)
- **Bug Fix**: OAuth `_SignInState` serialization refactored to use Pydantic `BaseModel` (#264)

---

# Microsoft 365 Agents SDK for Python - Release Notes v0.6.0

**Release Date:** November 18, 2025  
**Previous Version:** 0.5.0 (Released October 22, 2025)

## Major Features

- **FastAPI Integration Package** (#176) - New `microsoft-agents-hosting-fastapi` hosting option
- **Distributed Error Resources** (#223, #237, #240) - Standardized error codes (-60000 to -66999 ranges) with help URLs across all packages
- **TypingIndicator Simplification** (#212) - Explicit `start()`/`stop()` API, removed async locking complexity

## Bug Fixes

- ChannelServiceAdapter.create_conversation flow (#233)
- Streaming disabled for agentic requests on Teams (#243)
- HTTP client error handling with precise status code checks (#202)
- M365Copilot channel detection (#208, #210)
- Copilot Studio client conversation ID persistence (#195)
- Default max conversation ID length reduced to 150 (#196)

## Documentation

- Contributing guidelines for internal/external developers (#234)
- Type hints and docstring improvements (#207, #214)
- CODEOWNERS unified to agents-sdk team (#199)

---

# Microsoft 365 Agents SDK for Python - Release Notes v0.5.0

**Release Date:** October 22, 2025  
**Previous Version:** 0.4.0 (Released October 7, 2025)

## 🎉 What's New in 0.5.0

This release represents a significant step forward in the Microsoft 365 Agents SDK for Python, focusing on enhanced Python version support, improved developer experience, and robust new features for building enterprise-grade conversational agents.

---

## 🔄 Breaking Changes

### Python Version Requirements
- **Dropped Support:** Python 3.9 is no longer supported
- **New Minimum:** Python 3.10 is now the minimum required version
- **Migration:** Update your Python environment to 3.10 or later before upgrading

### Import Structure (from previous releases)
If you haven't already migrated from earlier versions, note the import structure change:

```python
# Old (no longer supported)
from microsoft.agents.activity import Activity

# New (current)
from microsoft_agents.activity import Activity
```
---


## 🚀 Major Features & Enhancements

### Expanded Python Version Support
The SDK now officially supports Python versions 3.10 through 3.14, providing developers with flexibility to use the latest Python features and improvements. This aligns with the currently [supported versions of Python](https://devguide.python.org/versions/). 

**Key Changes:**
- Added support for Python 3.12, 3.13, and 3.14
- Updated minimum Python requirement to 3.10 (dropped Python 3.9 support)
- Updated CI/CD pipelines to test against all supported Python versions
- Enhanced compatibility testing across the Python ecosystem

**Pull Requests:**
- [#177 - Add support for Python versions 3.12, 3.13, and 3.14](https://github.com/microsoft/Agents-for-python/pull/177)
- [#172 - Update Python version requirements to 3.10](https://github.com/microsoft/Agents-for-python/pull/172)

### Sub-Channel Identification Support
A powerful new feature that enables agents to handle complex channel routing and identification scenarios.

**New Capabilities:**
- Enhanced Activity model with sub-channel identification
- New `ChannelId` class for managing channel routing
- Support for channel-specific entity handling
- Improved conversation routing and context management

**Technical Details:**
- Added `_channel_id_field_mixin.py` for channel ID management
- Enhanced Activity serialization with channel identification
- New entity types for product information and geo-coordinates
- Comprehensive test coverage for sub-channel scenarios

**Pull Request:**
- [#150 - Support sub channel identification from Activities](https://github.com/microsoft/Agents-for-python/pull/150)

---

## 📚 Documentation & Developer Experience

### Comprehensive Library Documentation
Each package now includes detailed README files with examples, installation instructions, and usage guidance.

**New Documentation:**
- Individual README files for all 8 core libraries
- PyPI-friendly descriptions for better package discovery
- Comprehensive SDK overview and getting started guides
- Sample code and best practices for each component

**Libraries with New Documentation:**
- `microsoft-agents-activity` - Core activity handling and models
- `microsoft-agents-authentication-msal` - MSAL authentication integration
- `microsoft-agents-copilotstudio-client` - Copilot Studio connectivity
- `microsoft-agents-hosting-aiohttp` - AIOHTTP-based hosting
- `microsoft-agents-hosting-core` - Core hosting functionality
- `microsoft-agents-hosting-teams` - Microsoft Teams integration
- `microsoft-agents-storage-blob` - Azure Blob Storage support
- `microsoft-agents-storage-cosmos` - Azure Cosmos DB storage

**Pull Request:**
- [#157 - Author README files for each library and integrate into PyPI descriptions](https://github.com/microsoft/Agents-for-python/pull/157)

### Enhanced Type Annotations
Improved code clarity and IDE support through comprehensive type annotations across the SDK.

**Improvements:**
- Enhanced type hints for better IntelliSense support
- Improved static analysis capabilities
- Better error detection during development
- Consistent typing patterns across all modules

**Pull Request:**
- [#162 - Enhance type annotations in various modules](https://github.com/microsoft/Agents-for-python/pull/162)

---

## 🔧 Developer Tools & Quality Improvements

### PyTest Warning Cleanup
Eliminated test warnings to provide a cleaner development experience and stricter quality enforcement.

**Quality Improvements:**
- Cleaned up test classes to eliminate PyTest warnings
- Enhanced test reliability and consistency
- Improved CI/CD pipeline stability
- Better error reporting and debugging

**Pull Request:**
- [#168 - Cleanup test classes to eliminate warnings from PyTest](https://github.com/microsoft/Agents-for-python/pull/168)
- [#164 - Refactor testing functions to use create_ prefix](https://github.com/microsoft/Agents-for-python/pull/164)
- [#166 - Refactor timestamp handling in FileTranscriptStore](https://github.com/microsoft/Agents-for-python/pull/166)

---
## 🔐 Authentication & Security Enhancements

### OAuth Flow Consolidation
Simplified OAuth authentication flows for better security and ease of use.

**Improvements:**
- Consolidated OAuth flow `begin_flow` calls into single API
- New `getTokenOrSignInResource` API for streamlined authentication
- Reduced complexity in authentication setup
- Improved security patterns and best practices

**Pull Request:**
- [#146 - Consolidating OAuthFlow begin_flow calls](https://github.com/microsoft/Agents-for-python/pull/146)

### License Information
Added comprehensive license information to all package configurations for better compliance and transparency.

**Changes:**
- Modernize license tagging in all `pyproject.toml` files
- Improved package metadata for PyPI
- Enhanced compliance with open source standards
- Better legal clarity for enterprise adoption

**Pull Request:**
- [#161 - Add license information to pyproject.toml files](https://github.com/microsoft/Agents-for-python/pull/161)

---

## 🐛 Bug Fixes & Maintenance

### Activity Model Improvements
Removed deprecated "delay" activity type to simplify the activity model and improve clarity.

**Changes:**
- Removed "delay" activity as an implied activity type
- Simplified activity handling logic
- Improved activity model consistency

**Pull Request:**
- [#149 - Remove "delay" activity as an implied activity](https://github.com/microsoft/Agents-for-python/pull/149)

### Documentation Fixes
Multiple rounds of documentation improvements for better clarity and accuracy.

**Improvements:**
- Fixed documentation comments across multiple modules
- Improved code examples and usage patterns
- Enhanced API documentation
- Better consistency in documentation style

**Pull Requests:**
- [#155 - Yet another round of doc fixes](https://github.com/microsoft/Agents-for-python/pull/155)
- [#154 - Additional doc comment fixes](https://github.com/microsoft/Agents-for-python/pull/154)

---

## 📦 Package Information

### Included Libraries

This release includes the following 8 core libraries:

1. **microsoft-agents-activity** - Core activity models and handling
2. **microsoft-agents-authentication-msal** - MSAL authentication integration
3. **microsoft-agents-copilotstudio-client** - Copilot Studio client connectivity
4. **microsoft-agents-hosting-aiohttp** - AIOHTTP-based agent hosting
5. **microsoft-agents-hosting-core** - Core hosting functionality and abstractions
6. **microsoft-agents-hosting-teams** - Microsoft Teams-specific hosting
7. **microsoft-agents-storage-blob** - Azure Blob Storage integration
8. **microsoft-agents-storage-cosmos** - Azure Cosmos DB storage integration

### Python Version Support

- **Supported Versions:** Python 3.10, 3.11, 3.12, 3.13, 3.14
- **Minimum Required:** Python 3.10
- **Recommended:** Python 3.11 or later for optimal performance

---

## 🚀 Getting Started

### Installation

Install individual packages as needed:

```bash
pip install microsoft-agents-activity
pip install microsoft-agents-hosting-core
pip install microsoft-agents-hosting-aiohttp
# ... other packages as needed
```

### Quick Start

```python
from microsoft_agents.activity import Activity
from microsoft_agents.hosting.core import TurnContext
from microsoft_agents.hosting.aiohttp import start_agent_process

# Your agent implementation here
```

### Sample Applications

Explore comprehensive samples and documentation at:
- [Microsoft 365 Agents SDK Samples](https://github.com/microsoft/Agents)
- [Python-specific examples](https://github.com/microsoft/Agents-for-python/tree/main/test_samples)

---

## 🙏 Acknowledgments

Special thanks to all contributors who made this release possible, including the Microsoft 365 Agents team and the open source community for their valuable feedback and contributions.

---

## 📞 Support & Resources

- **Documentation:** [Microsoft 365 Agents SDK](https://aka.ms/agents)
- **Issues:** [GitHub Issues](https://github.com/microsoft/Agents-for-python/issues)
- **Samples:** [Agent Samples Repository](https://github.com/microsoft/Agents)
- **Community:** Join our developer community discussions

For technical support and questions, please use the GitHub Issues page or refer to our comprehensive documentation and samples.
