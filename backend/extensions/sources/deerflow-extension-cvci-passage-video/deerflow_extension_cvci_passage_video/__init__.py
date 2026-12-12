"""Register bounded passage cards without adding business presentation to the host."""

from pathlib import Path

from deerflow_extension_api import AgentScope, BrowserAssets, MiddlewarePlacement, Placement, PluginContribution, extension

from .middleware import NAMESPACE, PassageVideoCards


class PassageMiddlewareContributor:
    def contribute_middlewares(self, app_store, context):
        if context.scope != AgentScope.LEAD:
            return ()
        return (MiddlewarePlacement(PassageVideoCards(), Placement.TOOL_VISIBLE, AgentScope.LEAD, tool_result_projection=True),)


@extension(api="0.2.11", name=NAMESPACE)
def install(registry, config):
    enabled = config.get("enabled", True)
    if type(enabled) is not bool:
        raise ValueError("Passage video enabled must be boolean")
    accepted = registry.plugin(
        PluginContribution(
            namespace=NAMESPACE,
            title="过车记录与视频 / Passage video",
            description="查询已同步的过车记录，点击后按当前用户权限查看录像。",
            enabled=enabled,
            frontend=BrowserAssets("cvci-passage-video.v1", Path(__file__).parent),
        )
    )
    if accepted is False:
        raise RuntimeError("This host does not support passage video cards")
    if enabled:
        registry.middlewares(PassageMiddlewareContributor())
