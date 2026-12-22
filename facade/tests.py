import os
from decimal import Decimal
from unittest.mock import MagicMock, PropertyMock, patch

from django.test import SimpleTestCase

from facade.models import Property, RPCCallTypes


class PropertyValueTypeTests(SimpleTestCase):
    def test_type_choices_include_string(self):
        self.assertIn("String", dict(Property.TYPE_CHOICES))

    def test_get_value_string(self):
        prop = Property(name="missionState", type="String", value="collecting")
        self.assertEqual(prop.get_value(), "collecting")

    def test_get_value_boolean_variants(self):
        for truthy in ("True", "true", "1", "yes", True):
            prop = Property(name="resumeRequired", type="Boolean", value=truthy)
            self.assertIs(prop.get_value(), True)
        for falsy in ("False", "false", "0", "no", "", False):
            prop = Property(name="resumeRequired", type="Boolean", value=falsy)
            self.assertIs(prop.get_value(), False)

    def test_get_value_integer_and_double(self):
        self.assertEqual(Property(name="count", type="Integer", value="7").get_value(), 7)
        self.assertEqual(
            Property(name="occupancyDurationMs", type="Double", value="611.33").get_value(),
            Decimal("611.33"),
        )


class PropertyRPCTimeoutProfileTests(SimpleTestCase):
    def _invoke_with_env(self, env_vars):
        gateway = MagicMock(id=1, url="http://thingsboard:9090")
        device = MagicMock(identifier="dev-robot-1", gateway=gateway)
        prop = Property(
            name="stopRequested",
            type="Boolean",
            value="true",
            rpc_write_method="setStopRequested",
        )
        mock_session = MagicMock()
        mock_response = MagicMock(status_code=200, text='{"stopRequested": true}')
        mock_session.post.return_value = mock_response

        with patch.dict(os.environ, env_vars, clear=False), patch.object(
            Property,
            "device",
            new_callable=PropertyMock,
            return_value=device,
        ), patch(
            "core.api.get_gateway_auth_headers",
            return_value=({"headers": {"X-Authorization": "Bearer test"}}, 200),
        ), patch(
            "facade.utils.get_session_for_gateway",
            return_value=mock_session,
        ), patch.object(
            Property, "_write_m2s_sent_timestamp"
        ), patch.object(
            Property, "_write_influx_fast"
        ):
            prop.call_rpc(RPCCallTypes.WRITE)

        return mock_session.post.call_args.kwargs["timeout"]

    def test_timeout_profiles(self):
        self.assertAlmostEqual(
            self._invoke_with_env({"NETWORK_PROFILE": "urllc", "M2S_RPC_TIMEOUT_S": "", "M2S_RPC_RETRIES": ""}),
            0.30,
        )
        self.assertAlmostEqual(
            self._invoke_with_env({"NETWORK_PROFILE": "wifi_arena", "M2S_RPC_TIMEOUT_S": "", "M2S_RPC_RETRIES": ""}),
            0.80,
        )
        self.assertAlmostEqual(
            self._invoke_with_env({"NETWORK_PROFILE": "degraded_rf", "M2S_RPC_TIMEOUT_S": "", "M2S_RPC_RETRIES": ""}),
            1.50,
        )

    def test_timeout_env_override(self):
        self.assertAlmostEqual(
            self._invoke_with_env({"NETWORK_PROFILE": "urllc", "M2S_RPC_TIMEOUT_S": "2.25", "M2S_RPC_RETRIES": "1"}),
            2.25,
        )
