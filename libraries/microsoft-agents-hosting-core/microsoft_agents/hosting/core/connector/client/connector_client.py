# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

"""Connector Client for Microsoft Agents."""

from __future__ import annotations

import logging
import re
from typing import Any, Optional
from aiohttp import ClientSession
from io import BytesIO
from urllib.parse import quote

from microsoft_agents.activity import (
    Activity,
    AttachmentData,
    ChannelAccount,
    Channels,
    ConversationParameters,
    ConversationResourceResponse,
    ResourceResponse,
    RoleTypes,
    Transcript,
    ConversationsResult,
    PagedMembersResult,
)
from microsoft_agents.activity.channel_id import ChannelId
from microsoft_agents.hosting.core.connector import ConnectorClientBase
from ..attachments_base import AttachmentsBase
from ..conversations_base import ConversationsBase
from ..get_product_info import get_product_info
from ..telemetry import connector_spans as spans
from .._utils import _handle_request_error
from ._base_client import _BaseClient
from ._factory import _ClientSessionFactory

logger = logging.getLogger(__name__)


class AttachmentInfo:
    """Information about an attachment."""

    def __init__(self, **kwargs):
        """Initialize attachment metadata from name, type, and views values."""
        self.name = kwargs.get("name")
        self.type = kwargs.get("type")
        self.views = kwargs.get("views")


def normalize_outgoing_activity(data: Any) -> Any:
    """
    Normalizes an outgoing activity object for wire transmission.

    :param data: The activity object to normalize.
    :return: The normalized activity object.
    """
    # This is a placeholder for any transformations needed
    # Similar to the normalizeOutgoingActivity function in TypeScript
    return data


class AttachmentsOperations(AttachmentsBase, _BaseClient):
    """Perform attachment requests using a borrowed connector session."""

    def __init__(self, client: ClientSession):
        """Use the connector's session without taking ownership of it."""
        _BaseClient.__init__(self, client, owns_client=False)

    @property
    def client(self) -> ClientSession:
        """Get the underlying aiohttp ClientSession."""
        return self._client

    @client.setter
    def client(self, value: ClientSession):
        """Set the underlying aiohttp ClientSession."""
        self._client = value

    async def get_attachment_info(self, attachment_id: str) -> AttachmentInfo:
        """
        Retrieves attachment information by attachment ID.

        :param attachment_id: The ID of the attachment.
        :return: The attachment information.
        """
        if attachment_id is None:
            raise ValueError("attachmentId is required")

        with spans.ConnectorGetAttachmentInfo(attachment_id=attachment_id) as span:

            url = f"v3/attachments/{attachment_id}"

            logger.info("Getting attachment info for ID: %s", attachment_id)

            async with self._wrapped_client().get(url) as response:
                span.share(http_method="GET", status_code=response.status)

                if response.status != 200:
                    _handle_request_error(
                        logger, response, resource=f"v3/attachments/<attachment_id>"
                    )

                data = await response.json()
                return AttachmentInfo(**data)

    async def get_attachment(self, attachment_id: str, view_id: str) -> BytesIO:
        """
        Retrieves an attachment by attachment ID and view ID.

        :param attachment_id: The ID of the attachment.
        :param view_id: The ID of the view.
        :return: The attachment as a readable stream.
        """
        if attachment_id is None:
            logger.error(
                "AttachmentsOperations.get_attachment(): attachmentId is required",
                stack_info=True,
            )
            raise ValueError("attachmentId is required")
        if view_id is None:
            logger.error(
                "AttachmentsOperations.get_attachment(): viewId is required",
                stack_info=True,
            )
            raise ValueError("viewId is required")

        with spans.ConnectorGetAttachment(attachment_id, view_id) as span:

            url = f"v3/attachments/{attachment_id}/views/{view_id}"

            logger.info(
                "Getting attachment for ID: %s, View ID: %s", attachment_id, view_id
            )

            async with self._wrapped_client().get(url) as response:
                span.share(http_method="GET", status_code=response.status)

                if response.status in (301, 302):
                    logger.warning(
                        "Redirect when getting attachment: %s",
                        response.status,
                        stack_info=True,
                    )
                    return BytesIO()
                elif response.status >= 300:
                    _handle_request_error(
                        logger,
                        response,
                        resource=f"v3/attachments/<attachment_id>/views/<view_id>",
                    )

                data = await response.read()
                return BytesIO(data)

    def get_attachment_uri(self, attachment_id: str, view_id: str = "original") -> str:
        """
        Gets the URI of an attachment view.

        :param attachment_id: The ID of the attachment.
        :param view_id: The ID of the view, defaults to "original".
        :return: The URI of the attachment view.
        """
        if not attachment_id:
            logger.error(
                "AttachmentsOperations.get_attachment_uri(): attachmentId is required",
                stack_info=True,
            )
            raise ValueError("attachmentId is required")

        if not view_id:
            logger.error(
                "AttachmentsOperations.get_attachment_uri(): viewId is required",
                stack_info=True,
            )
            raise ValueError("viewId is required")

        base_url = str(self._client._base_url)
        if not base_url.endswith("/"):
            base_url += "/"

        return (
            f"{base_url}v3/attachments/{quote(attachment_id, safe='')}"
            f"/views/{quote(view_id, safe='')}"
        )


class ConversationsOperations(ConversationsBase, _BaseClient):
    """Perform conversation requests using a borrowed connector session."""

    def __init__(self, client: ClientSession, **kwargs):
        """
        Initialize conversation operations without taking session ownership.

        :param client: Session shared with the owning connector client.
        :param kwargs: Optional ``max_conversation_id_length``, defaulting to 150.
        """
        _BaseClient.__init__(self, client, owns_client=False)
        self._max_conversation_id_length = kwargs.get("max_conversation_id_length", 150)

    @property
    def client(self) -> ClientSession:
        """Get the underlying aiohttp ClientSession."""
        return self._client

    @client.setter
    def client(self, value: ClientSession):
        """Set the underlying aiohttp ClientSession."""
        self._client = value

    def _normalize_conversation_id(
        self, conversation_id: str, activity: Optional[Activity] = None
    ) -> str:
        """Truncate the ID and replace path characters for agentic agents traffic."""
        trimmed = conversation_id[: self._max_conversation_id_length]
        if activity is not None and self._should_sanitize_conversation_id(activity):
            return re.sub(r"[/\\#?]", "_", trimmed)
        return trimmed

    @staticmethod
    def _should_sanitize_conversation_id(activity: Activity) -> bool:
        """Return whether the activity has an agentic sender on the agents channel."""
        channel_id = activity.channel_id
        if not channel_id:
            return False
        base_channel = (
            channel_id.channel
            if isinstance(channel_id, ChannelId)
            else channel_id.split(":", 1)[0]
        )
        if base_channel != Channels.agents:
            return False
        from_property = activity.from_property
        if not from_property or not from_property.role:
            return False
        return from_property.role in (
            RoleTypes.agentic_identity,
            RoleTypes.agentic_user,
        )

    async def get_conversations(
        self, continuation_token: Optional[str] = None
    ) -> ConversationsResult:
        """
        Retrieves a list of conversations.

        :param continuation_token: The continuation token for pagination.
        :return: A list of conversations.
        """
        with spans.ConnectorGetConversations() as span:
            params = (
                {"continuationToken": continuation_token}
                if continuation_token
                else None
            )

            logger.info(
                "Getting conversations with continuation token: %s", continuation_token
            )

            async with self._wrapped_client().get(
                "v3/conversations", params=params
            ) as response:
                span.share(http_method="GET", status_code=response.status)

                if response.status != 200:
                    _handle_request_error(logger, response, resource="v3/conversations")

                data = await response.json()
                return ConversationsResult.model_validate(data)

    async def create_conversation(
        self, body: ConversationParameters
    ) -> ConversationResourceResponse:
        """
        Creates a new conversation.

        :param body: The conversation parameters.
        :return: The conversation resource response.
        """
        with spans.ConnectorCreateConversation() as span:
            logger.info("Creating a new conversation")

            async with self._wrapped_client().post(
                "v3/conversations",
                json=body.model_dump(by_alias=True, exclude_unset=True, mode="json"),
            ) as response:
                span.share(http_method="POST", status_code=response.status)

                if response.status not in (200, 201, 202):
                    _handle_request_error(logger, response, resource="v3/conversations")

                data = await response.json()
                return ConversationResourceResponse.model_validate(data)

    async def reply_to_activity(
        self, conversation_id: str, activity_id: str, body: Activity
    ) -> ResourceResponse:
        """
        Replies to an activity in a conversation.

        :param conversation_id: The ID of the conversation.
        :param activity_id: The ID of the activity.
        :param body: The activity object.
        :return: The resource response.
        """
        if not conversation_id or not activity_id:
            logger.error(
                "ConversationsOperations.reply_to_activity(): conversationId and activityId are required",
                stack_info=True,
            )
            raise ValueError("conversationId and activityId are required")

        with spans.ConnectorReplyToActivity(conversation_id, activity_id) as span:

            conversation_id = self._normalize_conversation_id(conversation_id, body)
            url = f"v3/conversations/{conversation_id}/activities/{activity_id}"

            logger.info(
                "Replying to activity: %s in conversation: %s. Activity type is %s",
                activity_id,
                conversation_id,
                body.type,
            )

            params = (
                {"isTargetedActivity": "true"}
                if ChannelId.get_channel(body.channel_id) == Channels.ms_teams
                and body.is_targeted_activity()
                else None
            )

            async with self._wrapped_client().post(
                url,
                params=params,
                json=body.model_dump(
                    by_alias=True, exclude_unset=True, exclude_none=True, mode="json"
                ),
            ) as response:
                span.share(http_method="POST", status_code=response.status)

                response_text = await response.text("utf-8")

                if response.status not in (200, 201, 202):
                    _handle_request_error(
                        logger,
                        response,
                        resource=f"v3/conversations/{conversation_id}/activities/{activity_id}",
                        response_body=response_text,
                    )

                if not response_text:
                    resource_response = ResourceResponse()
                else:
                    resource_response = ResourceResponse.model_validate_json(
                        response_text
                    )

                logger.info(
                    "Reply to conversation/activity: %s, %s",
                    resource_response.id,
                    activity_id,
                )

                return resource_response

    async def send_to_conversation(
        self, conversation_id: str, body: Activity
    ) -> ResourceResponse:
        """
        Sends an activity to a conversation.

        :param conversation_id: The ID of the conversation.
        :param body: The activity object.
        :return: The resource response.
        """
        if not conversation_id:
            logger.error(
                "ConversationsOperations.send_to_conversation(): conversationId is required",
                stack_info=True,
            )
            raise ValueError("conversationId is required")

        with spans.ConnectorSendToConversation(conversation_id, body.id) as span:

            conversation_id = self._normalize_conversation_id(conversation_id, body)
            url = f"v3/conversations/{conversation_id}/activities"

            logger.info(
                "Sending to conversation: %s. Activity type is %s",
                conversation_id,
                body.type,
            )

            params = (
                {"isTargetedActivity": "true"}
                if ChannelId.get_channel(body.channel_id) == Channels.ms_teams
                and body.is_targeted_activity()
                else None
            )

            async with self._wrapped_client().post(
                url,
                params=params,
                json=body.model_dump(by_alias=True, exclude_unset=True, mode="json"),
            ) as response:
                span.share(http_method="POST", status_code=response.status)

                if response.status not in (200, 201, 202):
                    response_body = await response.text("utf-8")
                    _handle_request_error(
                        logger,
                        response,
                        resource=f"v3/conversations/{conversation_id}/activities",
                        response_body=response_body,
                    )

                response_text = await response.text("utf-8")
                if not response_text:
                    return ResourceResponse()
                return ResourceResponse.model_validate_json(response_text)

    async def update_activity(
        self, conversation_id: str, activity_id: str, body: Activity
    ) -> ResourceResponse:
        """
        Updates an activity in a conversation.

        :param conversation_id: The ID of the conversation.
        :param activity_id: The ID of the activity.
        :param body: The activity object.
        :return: The resource response.
        """
        if not conversation_id or not activity_id:
            logger.error(
                "ConversationsOperations.update_activity(): conversationId and activityId are required",
                stack_info=True,
            )
            raise ValueError("conversationId and activityId are required")

        with spans.ConnectorUpdateActivity(conversation_id, activity_id) as span:

            conversation_id = self._normalize_conversation_id(conversation_id, body)
            url = f"v3/conversations/{conversation_id}/activities/{activity_id}"

            logger.info(
                "Updating activity: %s in conversation: %s. Activity type is %s",
                activity_id,
                conversation_id,
                body.type,
            )

            async with self._wrapped_client().put(
                url,
                json=body.model_dump(by_alias=True, exclude_unset=True),
            ) as response:
                if response.status not in (200, 201, 202):
                    response_body = await response.text("utf-8")
                    _handle_request_error(
                        logger,
                        response,
                        resource=f"v3/conversations/{conversation_id}/activities/{activity_id}",
                        response_body=response_body,
                    )

                data = await response.json()
                return ResourceResponse.model_validate(data)

    async def delete_activity(self, conversation_id: str, activity_id: str) -> None:
        """
        Deletes an activity from a conversation.

        :param conversation_id: The ID of the conversation.
        :param activity_id: The ID of the activity.
        """
        if not conversation_id or not activity_id:
            logger.error(
                "ConversationsOperations.delete_activity(): conversationId and activityId are required",
                stack_info=True,
            )
            raise ValueError("conversationId and activityId are required")

        with spans.ConnectorDeleteActivity(conversation_id, activity_id) as span:

            conversation_id = self._normalize_conversation_id(conversation_id)
            url = f"v3/conversations/{conversation_id}/activities/{activity_id}"

            logger.info(
                "Deleting activity: %s from conversation: %s",
                activity_id,
                conversation_id,
            )

            async with self._wrapped_client().delete(url) as response:
                span.share(http_method="DELETE", status_code=response.status)

                if response.status not in (200, 202):
                    _handle_request_error(
                        logger,
                        response,
                        resource=f"v3/conversations/{conversation_id}/activities/{activity_id}",
                    )

    async def upload_attachment(
        self, conversation_id: str, body: AttachmentData
    ) -> ResourceResponse:
        """
        Uploads an attachment to a conversation.

        :param conversation_id: The ID of the conversation.
        :param body: The attachment data.
        :return: The resource response.
        """
        if conversation_id is None:
            logger.error(
                "ConversationsOperations.upload_attachment(): conversationId is required",
                stack_info=True,
            )
            raise ValueError("conversationId is required")

        with spans.ConnectorUploadAttachment(conversation_id) as span:

            conversation_id = self._normalize_conversation_id(conversation_id)
            url = f"v3/conversations/{conversation_id}/attachments"

            logger.info(
                "Uploading attachment to conversation: %s, Attachment name: %s",
                conversation_id,
                body.name,
            )

            async with self._wrapped_client().post(
                url,
                json=body.model_dump(by_alias=True, exclude_unset=True, mode="json"),
            ) as response:
                span.share(http_method="POST", status_code=response.status)

                if response.status not in (200, 201, 202):
                    _handle_request_error(
                        logger,
                        response,
                        resource=f"v3/conversations/{conversation_id}/attachments",
                    )

                data = await response.json()
                return ResourceResponse.model_validate(data)

    async def get_conversation_members(
        self, conversation_id: str
    ) -> list[ChannelAccount]:
        """
        Gets the members of a conversation.

        :param conversation_id: The ID of the conversation.
        :return: A list of members.
        """
        if not conversation_id:
            logger.error(
                "ConversationsOperations.get_conversation_members(): conversationId is required",
                stack_info=True,
            )
            raise ValueError("conversationId is required")

        with spans.ConnectorGetConversationMembers() as span:

            conversation_id = self._normalize_conversation_id(conversation_id)
            url = f"v3/conversations/{conversation_id}/members"

            logger.info(
                "Getting conversation members for conversation: %s", conversation_id
            )

            async with self._wrapped_client().get(url) as response:
                span.share(http_method="GET", status_code=response.status)

                if response.status != 200:
                    _handle_request_error(
                        logger,
                        response,
                        resource=f"v3/conversations/{conversation_id}/members",
                    )

                data = await response.json()
                return [ChannelAccount.model_validate(member) for member in data]

    async def get_conversation_member(
        self, conversation_id: str, member_id: str
    ) -> ChannelAccount:
        """
        Gets a member of a conversation.

        :param conversation_id: The ID of the conversation.
        :param member_id: The ID of the member.
        :return: The member.
        """
        if not conversation_id or not member_id:
            logger.error(
                "ConversationsOperations.get_conversation_member(): conversationId and memberId are required",
                stack_info=True,
            )
            raise ValueError("conversationId and memberId are required")

        with spans.ConnectorGetConversationMembers() as span:

            conversation_id = self._normalize_conversation_id(conversation_id)
            url = f"v3/conversations/{conversation_id}/members/{member_id}"

            logger.info(
                "Getting conversation member: %s from conversation: %s",
                member_id,
                conversation_id,
            )

            async with self._wrapped_client().get(url) as response:
                span.share(http_method="GET", status_code=response.status)

                if response.status != 200:
                    _handle_request_error(
                        logger,
                        response,
                        resource=f"v3/conversations/{conversation_id}/members/{member_id}",
                    )

                data = await response.json()
                return ChannelAccount.model_validate(data)

    async def delete_conversation_member(
        self, conversation_id: str, member_id: str
    ) -> None:
        """
        Deletes a member from a conversation.

        :param conversation_id: The ID of the conversation.
        :param member_id: The ID of the member.
        """
        if not conversation_id or not member_id:
            logger.error(
                "ConversationsOperations.delete_conversation_member(): conversationId and memberId are required",
                stack_info=True,
            )
            raise ValueError("conversationId and memberId are required")

        conversation_id = self._normalize_conversation_id(conversation_id)
        url = f"v3/conversations/{conversation_id}/members/{member_id}"

        logger.info(
            "Deleting conversation member: %s from conversation: %s",
            member_id,
            conversation_id,
        )

        async with self._wrapped_client().delete(url) as response:
            if response.status not in (200, 204):
                _handle_request_error(
                    logger,
                    response,
                    resource=f"v3/conversations/{conversation_id}/members/{member_id}",
                )

    async def get_activity_members(
        self, conversation_id: str, activity_id: str
    ) -> list[ChannelAccount]:
        """
        Gets the members who were involved in an activity.

        :param conversation_id: The ID of the conversation.
        :param activity_id: The ID of the activity.
        :return: A list of members.
        """
        if not conversation_id or not activity_id:
            logger.error(
                "ConversationsOperations.get_activity_members(): conversationId and activityId are required",
                stack_info=True,
            )
            raise ValueError("conversationId and activityId are required")

        conversation_id = self._normalize_conversation_id(conversation_id)
        url = f"v3/conversations/{conversation_id}/activities/{activity_id}/members"

        logger.info(
            "Getting activity members for conversation: %s, Activity ID: %s",
            conversation_id,
            activity_id,
        )

        async with self._wrapped_client().get(url) as response:
            if response.status != 200:
                _handle_request_error(
                    logger,
                    response,
                    resource=f"v3/conversations/{conversation_id}/activities/{activity_id}/members",
                )

            data = await response.json()
            return [ChannelAccount.model_validate(member) for member in data]

    async def get_conversation_paged_members(
        self,
        conversation_id: str,
        page_size: Optional[int] = None,
        continuation_token: Optional[str] = None,
    ) -> PagedMembersResult:
        """
        Gets the members of a conversation with pagination.

        :param conversation_id: The ID of the conversation.
        :param page_size: The page size.
        :param continuation_token: The continuation token for pagination.
        :return: A paged list of members.
        """
        if not conversation_id:
            logger.error(
                "ConversationsOperations.get_conversation_paged_members(): conversationId is required",
                stack_info=True,
            )
            raise ValueError("conversationId is required")

        params = {}
        if page_size is not None:
            params["pageSize"] = str(page_size)
        if continuation_token is not None:
            params["continuationToken"] = continuation_token

        conversation_id = self._normalize_conversation_id(conversation_id)
        url = f"v3/conversations/{conversation_id}/pagedmembers"

        logger.info(
            "Getting paged members for conversation: %s, Page Size: %s, Continuation Token: %s",
            conversation_id,
            page_size,
            continuation_token,
        )

        async with self._wrapped_client().get(url, params=params) as response:
            if response.status != 200:
                _handle_request_error(
                    logger,
                    response,
                    resource=f"v3/conversations/{conversation_id}/pagedmembers",
                )

            data = await response.json()
            return PagedMembersResult.model_validate(data)

    async def send_conversation_history(
        self, conversation_id: str, body: Transcript
    ) -> ResourceResponse:
        """
        Sends conversation history to a conversation.

        :param conversation_id: The ID of the conversation.
        :param body: The conversation history.
        :return: The resource response.
        """
        if not conversation_id:
            logger.error(
                "ConversationsOperations.send_conversation_history(): conversationId is required",
                stack_info=True,
            )
            raise ValueError("conversationId is required")

        conversation_id = self._normalize_conversation_id(conversation_id)
        url = f"v3/conversations/{conversation_id}/activities/history"

        logger.info("Sending conversation history to conversation: %s", conversation_id)
        async with self._wrapped_client().post(
            url,
            json=body.model_dump(
                by_alias=True, exclude_unset=True, exclude_none=True, mode="json"
            ),
        ) as response:
            if response.status not in (200, 201, 202):
                _handle_request_error(
                    logger,
                    response,
                    resource=f"v3/conversations/{conversation_id}/activities/history",
                )

            data = await response.json()
            return ResourceResponse.model_validate(data)


class ConnectorClient(_BaseClient, ConnectorClientBase):
    """
    ConnectorClient is a client for interacting with the Microsoft M365 Agents SDK Connector API.
    """

    def __init__(
        self,
        endpoint: str,
        token: str,
        *,
        session: ClientSession | _ClientSessionFactory | None = None,
    ):
        """
        Initialize a new instance of ConnectorClient.

        The client closes its session on close or async context-manager exit,
        including a session supplied by the caller.

        :param endpoint: Base URL for channel service requests.
        :param token: Bearer token for authenticating requests.
        :param session: Existing session, factory, or None to create a default
            session. New sessions receive the normalized endpoint as ``base_url``;
            supplied sessions must already have the appropriate base URL.
        """
        if not endpoint.endswith("/"):
            endpoint += "/"

        # Create session with the base URL
        _session = _BaseClient._create_session(
            session, constructor_args=dict(base_url=endpoint)
        )
        _BaseClient.__init__(self, _session)

        # Configure headers with JSON acceptance
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": _session.headers.get("User-Agent", get_product_info()),
        }
        _session.headers.update(headers)

        logger.debug(
            "ConnectorClient initialized with endpoint: %s and headers: %s",
            endpoint,
            headers,
        )

        if len(token) > 1:
            _session.headers.update({"Authorization": f"Bearer {token}"})

        self._attachments = AttachmentsOperations(
            self.client
        )  # Will implement if needed
        self._conversations = ConversationsOperations(
            self.client
        )  # Will implement if needed

    @property
    def client(self) -> ClientSession:
        """
        Gets the underlying HTTP client session.

        :return: The aiohttp ClientSession used for HTTP requests.
        """
        return self._client

    @client.setter
    def client(self, value: ClientSession) -> None:
        """
        Sets the underlying HTTP client session.

        :param value: The aiohttp ClientSession to use for HTTP requests.
        """
        self._client = value

    @property
    def base_uri(self) -> str:
        """
        Gets the base URI for the client.

        :return: The base URI.
        """
        return str(self.client._base_url)

    @property
    def attachments(self) -> AttachmentsBase:
        """
        Gets the attachments operations.

        :return: The attachments operations.
        """
        return self._attachments

    @property
    def conversations(self) -> ConversationsBase:
        """
        Gets the conversations operations.

        :return: The conversations operations.
        """
        return self._conversations
