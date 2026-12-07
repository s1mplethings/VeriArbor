from .client import CompletionClient, ModelRoleConfig, ProviderCompletion, parse_json_object
from .routing import ALLOWED_PROVIDER_IDS, CGKNModelRouting, ModelRoutingSnapshot

__all__ = [
    "ALLOWED_PROVIDER_IDS", "CGKNModelRouting", "CompletionClient", "GatewayCompletionClient",
    "GatewayCompletionError", "ModelRoleConfig", "ModelRoutingSnapshot",
    "ProviderCompletion", "completion_client_from_environment", "parse_json_object",
]


def __getattr__(name):
    """Keep the live Gateway optional for consumers of the neutral protocol."""
    if name not in {'GatewayCompletionClient', 'GatewayCompletionError', 'completion_client_from_environment'}:
        raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
    from . import gateway_client

    return getattr(gateway_client, name)

