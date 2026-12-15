# Handling Attachments

This sample agent demonstrates how to send and receive attachments:

- **Inline attachments (option 1)** - an image embedded directly in the activity as a base64 data URI.
- **Internet attachments (option 2)** - an image URL sent to the channel/client to display; the agent does not download the image.
- **Uploaded attachments (option 3, Microsoft Teams only)** - an image uploaded to the channel via the connector client and referenced by its attachment URI.
- **Incoming attachments** - files sent by the user are automatically downloaded (via `AttachmentDownloader` and `M365AttachmentDownloader`) and echoed back as an inline attachment.

## Setup

1. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

2. **Install Microsoft Agents libraries** (from the root of the repository):
   ```bash
   pip install -e libraries/microsoft-agents-activity
   pip install -e libraries/microsoft-agents-hosting-core
   pip install -e libraries/microsoft-agents-authentication-msal
   pip install -e libraries/microsoft-agents-hosting-fastapi
   ```

3. **Configure environment variables:**
   - Copy `env.TEMPLATE` to `.env`
   - Fill in the required configuration values (`CLIENTID`, `CLIENTSECRET`, `TENANTID`)

Both `env.TEMPLATE` and `extended_env.TEMPLATE` currently enable outbound
validation with the default Microsoft hosts and allow all calling applications
(`TOKENVALIDATION__ALLOWEDCALLERS=*`; JWT validation still applies).
The adapter and both downloaders explicitly share the configured validator.
Explicitly add any other required download hosts, including tenant-specific
SharePoint or Azure Blob hosts, using `OUTBOUNDHOSTVALIDATOR__HOSTS__0` and
subsequent indices. The defaults are a specific service-host list, not all
Microsoft-owned domains.

## What outbound validation covers

Incoming attachments are downloaded by `AgentApplication` before the message
handler runs and become available in `state.temp.input_files`. The sample echoes
the first downloaded file back inline. To exercise download validation, send an
attachment to the agent through a connected channel.

Option 2 only sends a URL in an outgoing activity. The channel/client fetches
the image, so the agent's validator does not check that image URL. Adapter
validation still applies to the channel endpoint used to send the activity.
Proactive sends follow the same distinction; sending a URL is not a server-side
download.

## Running the sample

Run from the `handling_attachments` sample directory (not from `src/`), so that the `resources/` folder used by the "Inline Attachment" and "Upload Attachment" options can be resolved relative to the current working directory:

```bash
python -m src.main
```

The agent will start on `http://localhost:3978` by default. You can change the port by setting the `PORT` environment variable.

Connect to the agent with the [M365 Agents Playground](https://github.com/OfficeDev/microsoft-365-agents-toolkit) or Microsoft Teams and select one of the options presented by the agent.
