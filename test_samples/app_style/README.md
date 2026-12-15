# App-style samples

This folder contains app-style aiohttp samples for echo, authorization, Copilot Studio, and streaming using the Microsoft 365 Agents Python SDK.

## Setup

Follow the [common sample setup](../README.md#common-setup), then run these agents
from `test_samples\app_style`. Copy either `env.TEMPLATE` or
`extended_env.TEMPLATE` to `.env` and configure the service connection's
`CLIENTID`, `CLIENTSECRET`, and `TENANTID`. Configure the OAuth handlers needed
by the selected sample as well.

| Sample | Run | Purpose |
| --- | --- | --- |
| Empty | `python empty_agent.py` | Basic echo agent with transcript logging. |
| Authorization | `python authorization_agent.py` | Graph, GitHub, and Copilot Studio OAuth handlers. |
| Copilot Studio bridge | `python mcs_agent.py` | Relay channel messages to a Copilot Studio agent using delegated authentication. |
| Streaming | `python streaming_agent.py` | Stream a response back to the channel. |

### Outbound host and caller validation

Copy `extended_env.TEMPLATE` to `.env` to enable the default Microsoft host
allowlist and allow all calling applications (JWT validation still applies).
Each sample explicitly passes the configured validator to its adapter.
The original `env.TEMPLATE` leaves outbound validation disabled.

The default list contains specific service hosts, not every Microsoft-owned
domain. Add other required hosts using `OUTBOUNDHOSTVALIDATOR__HOSTS__0` and
subsequent indices. This wiring covers adapter/channel requests, not unrelated
HTTP calls made by application code or the Copilot Studio client.

`TOKENVALIDATION__ALLOWEDCALLERS=*` does not bypass JWT validation. Replace `*`
with the intended calling application IDs to restrict callers.

## Authorization sample

`authorization_agent.py` loads authorization handlers from the environment through
`Authorization(..., config=agents_sdk_config)`. Status and logout use the fixed handler
names `GRAPH`, `GITHUB`, and `MCS` defined in `env.TEMPLATE`.

Copy `env.TEMPLATE` to `.env`, configure the Azure Bot OAuth connections and any
OBO connection settings, then run `python authorization_agent.py`.

Commands: `login`, `status`, `profile`, `github profile`, `all profiles`, `prs`,
and `logout`. Protected routes start sign-in automatically; the SDK handles OAuth
callbacks and verification codes. `login` signs in to Graph and GitHub. `status`
does not start sign-in, and `logout` signs out of all three handlers. `prs` lists
open pull requests from `octocat/Hello-World`.

## Copilot Studio bridge sample

`mcs_agent.py` is a hosted agent, unlike the standalone
[Copilot Studio console client](../copilot_studio_client_sample/app.py). It uses
the `MCS` OAuth handler and an on-behalf-of exchange for the Power Platform API,
then keeps the Copilot Studio conversation ID in conversation state.
`/logout` signs out of the `MCS` handler.

Configure the `MCS` OAuth handler and its OBO connection in the template, plus
these custom settings:

| Setting | Meaning |
| --- | --- |
| `COPILOTSTUDIOAGENT__ENVIRONMENTID` | Power Platform environment ID. |
| `COPILOTSTUDIOAGENT__SCHEMANAME` | Copilot Studio agent schema name. |
| `COPILOTSTUDIOAGENT__TENANTID` | Microsoft Entra tenant ID. |
| `COPILOTSTUDIOAGENT__AGENTAPPID` | Application ID required by the sample's connection settings. |

The sample reads this custom section separately because the SDK configuration
loader retains only recognized SDK sections. Its `MemoryStorage` keeps
conversation state only until the process restarts.

## Proactive messaging sample

See the [dedicated proactive sample](../proactive/README.md) for conversation
storage, continuation, OAuth, and externally triggered notifications using
`AgentApplication.proactive`.
