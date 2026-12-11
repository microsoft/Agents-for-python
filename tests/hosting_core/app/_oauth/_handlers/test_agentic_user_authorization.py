from math import exp
import pytest

from microsoft_agents.activity import (
    Activity,
    ChannelAccount,
    RoleTypes,
    TokenResponse,
)
from microsoft_agents.activity.config import Configuration

from microsoft_agents.authentication.msal import MsalAuth, MsalConnectionManager

from microsoft_agents.hosting.core import ClaimsIdentity
from microsoft_agents.hosting.core.app.oauth import AgenticUserAuthorization
from microsoft_agents.hosting.core.storage import MemoryStorage
from microsoft_agents.hosting.core._oauth import _FlowStateTag

from tests._common.data import DEFAULT_TEST_VALUES, AGENTIC_TEST_ENV_DICT
from tests._common.mock_utils import mock_class

from .._common import (
    create_testing_TurnContext_magic,
)

DEFAULTS = DEFAULT_TEST_VALUES()
AGENTIC_ENV_DICT = AGENTIC_TEST_ENV_DICT()


class TestUtils:
    def setup_method(self, mocker):

        def my_func(context):
            context.activity.recipient.tenant_id = DEFAULTS.tenant_id
            context.identity = ClaimsIdentity(
                claims={"aud": DEFAULTS.ms_app_id}, authentication_type="test"
            )
            return context

        self.TurnContext = lambda *args, **kwargs: my_func(
            create_testing_TurnContext_magic(*args, **kwargs)
        )

    @pytest.fixture
    def storage(self):
        return MemoryStorage()

    @pytest.fixture
    def connection_manager(self, mocker):
        return MsalConnectionManager(config=Configuration(AGENTIC_ENV_DICT))

    @pytest.fixture
    def auth_handler_settings(self):
        return AGENTIC_ENV_DICT["AGENTAPPLICATION"]["USERAUTHORIZATION"]["HANDLERS"][
            DEFAULTS.agentic_auth_handler_id
        ]["SETTINGS"]

    @pytest.fixture
    def agentic_auth(self, storage, connection_manager, auth_handler_settings):
        return AgenticUserAuthorization(
            storage,
            connection_manager,
            config=auth_handler_settings,
            auth_handler_id=DEFAULTS.agentic_auth_handler_id,
        )

    @pytest.fixture(params=[RoleTypes.user, RoleTypes.skill, RoleTypes.agent])
    def non_agentic_role(self, request):
        return request.param

    @pytest.fixture(params=[RoleTypes.agentic_user, RoleTypes.agentic_identity])
    def agentic_role(self, request):
        return request.param

    def mock_provider(
        self, mocker, app_token="bot_token", instance_token=None, user_token=None
    ):
        mock_provider = mocker.Mock(spec=MsalAuth)
        mock_provider.get_agentic_instance_token = mocker.AsyncMock(
            return_value=[instance_token, app_token]
        )
        mock_provider.get_agentic_user_token = mocker.AsyncMock(return_value=user_token)
        return mock_provider

    def mock_class_provider(
        self, mocker, app_token="bot_token", instance_token=None, user_token=None
    ):
        instance = self.mock_provider(mocker, app_token, instance_token, user_token)
        mock_class(mocker, MsalAuth, instance)


class TestAgenticUserAuthorization(TestUtils):
    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ["instance", "user"])
    @pytest.mark.parametrize("alt_blueprint", [None, "alternate-blueprint"])
    async def test_anonymous_identity_rejected_before_provider_lookup(
        self,
        mocker,
        agentic_role,
        auth_handler_settings,
        method,
        alt_blueprint,
    ):
        """Reject anonymous identities before default or alternate provider lookup."""
        provider = self.mock_provider(mocker)
        connections = mocker.Mock(spec=MsalConnectionManager)
        connections.get_token_provider.return_value = provider
        connections.get_connection.return_value = provider
        auth = AgenticUserAuthorization(
            MemoryStorage(),
            connections,
            config={**auth_handler_settings, "_alt_blueprint_name": alt_blueprint},
            auth_handler_id=DEFAULTS.agentic_auth_handler_id,
        )
        context = self.TurnContext(
            mocker,
            activity=Activity(
                type="message",
                recipient=ChannelAccount(
                    role=agentic_role,
                    agentic_app_id=DEFAULTS.agentic_instance_id,
                    agentic_user_id=DEFAULTS.agentic_user_id,
                ),
            ),
        )
        context.identity = ClaimsIdentity()

        with pytest.raises(PermissionError, match="Authenticated identity required"):
            if method == "instance":
                await auth.get_agentic_instance_token(context)
            else:
                await auth.get_agentic_user_token(context, ["user.Read"])

        connections.get_token_provider.assert_not_called()
        connections.get_connection.assert_not_called()
        provider.get_agentic_instance_token.assert_not_awaited()
        provider.get_agentic_user_token.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("method", "missing_field", "message"),
        [
            ("instance", "tenant_id", "missing agentic tenant Id"),
            ("user", "tenant_id", "missing agentic tenant Id"),
            (
                "user",
                "agentic_app_id",
                "missing agentic User Id or agentic instance Id",
            ),
        ],
    )
    async def test_missing_identity_fields_raise_value_error(
        self,
        mocker,
        agentic_role,
        auth_handler_settings,
        method,
        missing_field,
        message,
    ):
        """Incomplete agentic context raises ValueError without acquiring tokens."""
        provider = self.mock_provider(mocker)
        connections = mocker.Mock(spec=MsalConnectionManager)
        connections.get_token_provider.return_value = provider
        auth = AgenticUserAuthorization(
            MemoryStorage(),
            connections,
            config=auth_handler_settings,
            auth_handler_id=DEFAULTS.agentic_auth_handler_id,
        )
        context = self.TurnContext(
            mocker,
            activity=Activity(
                type="message",
                recipient=ChannelAccount(
                    role=agentic_role,
                    agentic_app_id=DEFAULTS.agentic_instance_id,
                    agentic_user_id=DEFAULTS.agentic_user_id,
                ),
            ),
        )
        setattr(context.activity.recipient, missing_field, None)

        with pytest.raises(ValueError, match=message):
            if method == "instance":
                await auth.get_agentic_instance_token(context)
            else:
                await auth.get_agentic_user_token(context, ["user.Read"])

        provider.get_agentic_instance_token.assert_not_awaited()
        provider.get_agentic_user_token.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_agentic_instance_token_not_agentic(
        self, mocker, non_agentic_role, agentic_auth
    ):
        activity = Activity(
            type="message",
            recipient=ChannelAccount(
                agentic_user_id=DEFAULTS.agentic_user_id,
                agentic_app_id=DEFAULTS.agentic_instance_id,
                role=non_agentic_role,
            ),
        )
        context = self.TurnContext(mocker, activity=activity)
        assert await agentic_auth.get_agentic_instance_token(context) == TokenResponse()

    @pytest.mark.asyncio
    async def test_get_agentic_user_token_not_agentic(
        self, mocker, non_agentic_role, agentic_auth
    ):
        activity = Activity(
            type="message",
            recipient=ChannelAccount(
                agentic_user_id=DEFAULTS.agentic_user_id,
                agentic_app_id=DEFAULTS.agentic_instance_id,
                role=non_agentic_role,
            ),
        )
        context = self.TurnContext(mocker, activity=activity)
        assert (
            await agentic_auth.get_agentic_user_token(context, ["user.Read"])
            == TokenResponse()
        )

    @pytest.mark.asyncio
    async def test_get_agentic_user_token_agentic_no_user_id(
        self, mocker, agentic_role, agentic_auth
    ):
        activity = Activity(
            type="message",
            recipient=ChannelAccount(
                agentic_app_id=DEFAULTS.agentic_instance_id, role=agentic_role
            ),
        )
        context = self.TurnContext(mocker, activity=activity)
        assert (
            await agentic_auth.get_agentic_user_token(context, ["user.Read"])
            == TokenResponse()
        )

    @pytest.mark.asyncio
    async def test_get_agentic_instance_token_is_agentic(
        self, mocker, agentic_role, agentic_auth, auth_handler_settings
    ):
        mock_provider = self.mock_provider(mocker, instance_token=DEFAULTS.token)
        connection_manager = mocker.Mock(spec=MsalConnectionManager)
        connection_manager.get_token_provider = mocker.Mock(return_value=mock_provider)

        agentic_auth = AgenticUserAuthorization(
            MemoryStorage(),
            connection_manager,
            config=auth_handler_settings,
            auth_handler_id=DEFAULTS.agentic_auth_handler_id,
        )

        activity = Activity(
            type="message",
            recipient=ChannelAccount(
                agentic_user_id="some_id",
                agentic_app_id=DEFAULTS.agentic_instance_id,
                role=agentic_role,
            ),
        )
        context = self.TurnContext(mocker, activity=activity)

        token = await agentic_auth.get_agentic_instance_token(context)
        assert token == TokenResponse(token=DEFAULTS.token)
        mock_provider.get_agentic_instance_token.assert_called_once_with(
            DEFAULTS.tenant_id, DEFAULTS.agentic_instance_id
        )

    @pytest.mark.asyncio
    async def test_get_agentic_user_token_is_agentic(
        self, mocker, agentic_role, agentic_auth, auth_handler_settings
    ):
        mock_provider = self.mock_provider(mocker, user_token=DEFAULTS.token)

        connection_manager = mocker.Mock(spec=MsalConnectionManager)
        connection_manager.get_token_provider = mocker.Mock(return_value=mock_provider)

        agentic_auth = AgenticUserAuthorization(
            MemoryStorage(),
            connection_manager,
            config=auth_handler_settings,
            auth_handler_id=DEFAULTS.agentic_auth_handler_id,
        )

        activity = Activity(
            type="message",
            recipient=ChannelAccount(
                agentic_user_id="some_id",
                agentic_app_id=DEFAULTS.agentic_instance_id,
                role=agentic_role,
            ),
        )
        context = self.TurnContext(mocker, activity=activity)

        token = await agentic_auth.get_agentic_user_token(context, ["user.Read"])
        assert token == TokenResponse(token=DEFAULTS.token)
        mock_provider.get_agentic_user_token.assert_called_once_with(
            DEFAULTS.tenant_id, DEFAULTS.agentic_instance_id, "some_id", ["user.Read"]
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "scopes_list, expected_scopes_list",
        [
            (["user.Read"], ["user.Read"]),
            ([], ["user.Read", "Mail.Read"]),
            (None, ["user.Read", "Mail.Read"]),
        ],
    )
    async def test_sign_in_success(
        self,
        mocker,
        scopes_list,
        agentic_role,
        expected_scopes_list,
        auth_handler_settings,
    ):
        mock_provider = self.mock_provider(mocker, user_token="my_token")

        connection_manager = mocker.Mock(spec=MsalConnectionManager)
        connection_manager.get_token_provider = mocker.Mock(return_value=mock_provider)

        agentic_auth = AgenticUserAuthorization(
            MemoryStorage(),
            connection_manager,
            config=auth_handler_settings,
            auth_handler_id=DEFAULTS.agentic_auth_handler_id,
        )
        activity = Activity(
            type="message",
            recipient=ChannelAccount(
                agentic_user_id="some_id",
                agentic_app_id=DEFAULTS.agentic_instance_id,
                role=agentic_role,
            ),
        )
        context = self.TurnContext(mocker, activity=activity)
        res = await agentic_auth._sign_in(context, "my_connection", scopes_list)
        assert res.token_response.token == "my_token"
        assert res.tag == _FlowStateTag.COMPLETE

        mock_provider.get_agentic_user_token.assert_called_once_with(
            DEFAULTS.tenant_id,
            DEFAULTS.agentic_instance_id,
            "some_id",
            expected_scopes_list,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "scopes_list, expected_scopes_list",
        [
            (["user.Read"], ["user.Read"]),
            ([], ["user.Read", "Mail.Read"]),
            (None, ["user.Read", "Mail.Read"]),
        ],
    )
    async def test_sign_in_failure(
        self,
        mocker,
        scopes_list,
        agentic_role,
        expected_scopes_list,
        auth_handler_settings,
    ):
        mock_provider = self.mock_provider(mocker, user_token=None)

        connection_manager = mocker.Mock(spec=MsalConnectionManager)
        connection_manager.get_token_provider = mocker.Mock(return_value=mock_provider)

        agentic_auth = AgenticUserAuthorization(
            MemoryStorage(),
            connection_manager,
            config=auth_handler_settings,
            auth_handler_id=DEFAULTS.agentic_auth_handler_id,
        )
        activity = Activity(
            type="message",
            recipient=ChannelAccount(
                agentic_user_id="some_id",
                agentic_app_id=DEFAULTS.agentic_instance_id,
                role=agentic_role,
            ),
        )
        context = self.TurnContext(mocker, activity=activity)
        res = await agentic_auth._sign_in(context, "my_connection", scopes_list)
        assert not res.token_response
        assert res.tag == _FlowStateTag.FAILURE

        mock_provider.get_agentic_user_token.assert_called_once_with(
            DEFAULTS.tenant_id,
            DEFAULTS.agentic_instance_id,
            "some_id",
            expected_scopes_list,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "scopes_list, expected_scopes_list",
        [
            (["user.Read"], ["user.Read"]),
            ([], ["user.Read", "Mail.Read"]),
            (None, ["user.Read", "Mail.Read"]),
        ],
    )
    async def test_get_refreshed_token_success(
        self,
        mocker,
        scopes_list,
        agentic_role,
        expected_scopes_list,
        auth_handler_settings,
    ):
        mock_provider = self.mock_provider(mocker, user_token="my_token")

        connection_manager = mocker.Mock(spec=MsalConnectionManager)
        connection_manager.get_token_provider = mocker.Mock(return_value=mock_provider)

        agentic_auth = AgenticUserAuthorization(
            MemoryStorage(),
            connection_manager,
            config=auth_handler_settings,
            auth_handler_id=DEFAULTS.agentic_auth_handler_id,
        )
        activity = Activity(
            type="message",
            recipient=ChannelAccount(
                agentic_user_id="some_id",
                agentic_app_id=DEFAULTS.agentic_instance_id,
                role=agentic_role,
            ),
        )
        context = self.TurnContext(mocker, activity=activity)
        res = await agentic_auth.get_refreshed_token(
            context, "my_connection", scopes_list
        )
        assert res == TokenResponse(token="my_token")

        mock_provider.get_agentic_user_token.assert_called_once_with(
            DEFAULTS.tenant_id,
            DEFAULTS.agentic_instance_id,
            "some_id",
            expected_scopes_list,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "scopes_list, expected_scopes_list",
        [
            (["user.Read"], ["user.Read"]),
            ([], ["user.Read", "Mail.Read"]),
            (None, ["user.Read", "Mail.Read"]),
        ],
    )
    async def test_get_refreshed_token_failure(
        self,
        mocker,
        scopes_list,
        agentic_role,
        expected_scopes_list,
        auth_handler_settings,
    ):
        mock_provider = self.mock_provider(mocker, user_token=None)

        connection_manager = mocker.Mock(spec=MsalConnectionManager)
        connection_manager.get_token_provider = mocker.Mock(return_value=mock_provider)

        agentic_auth = AgenticUserAuthorization(
            MemoryStorage(),
            connection_manager,
            config=auth_handler_settings,
            auth_handler_id=DEFAULTS.agentic_auth_handler_id,
        )
        activity = Activity(
            type="message",
            recipient=ChannelAccount(
                agentic_user_id="some_id",
                agentic_app_id=DEFAULTS.agentic_instance_id,
                role=agentic_role,
            ),
        )
        context = self.TurnContext(mocker, activity=activity)
        res = await agentic_auth.get_refreshed_token(
            context, "my_connection", scopes_list
        )
        assert res == TokenResponse()
        mock_provider.get_agentic_user_token.assert_called_once_with(
            DEFAULTS.tenant_id,
            DEFAULTS.agentic_instance_id,
            "some_id",
            expected_scopes_list,
        )
