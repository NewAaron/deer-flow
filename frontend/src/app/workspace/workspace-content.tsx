import { cookies } from "next/headers";
import { Toaster } from "sonner";

import { QueryClientProvider } from "@/components/query-client-provider";
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar";
import { CommandPalette } from "@/components/workspace/command-palette";
import { GatewayOfflineBanner } from "@/components/workspace/gateway-offline-banner";
import { ModelLoadErrorBanner } from "@/components/workspace/model-load-error-banner";
import { SettingsDialogHost } from "@/components/workspace/settings";
import { WorkspaceBrandHeader } from "@/components/workspace/workspace-brand";
import { WorkspaceSettingsDeepLink } from "@/components/workspace/workspace-settings-deep-link";
import { WorkspaceSidebar } from "@/components/workspace/workspace-sidebar";
import { ExtensionPageBootstrap } from "@/core/extensions/hooks";
import { AssistantDisplayBoundary } from "@/core/features/assistant-display";
import { UserPreferencesBoundary } from "@/core/settings/user-preferences-boundary";

function parseSidebarOpenCookie(
  value: string | undefined,
): boolean | undefined {
  if (value === "true") return true;
  if (value === "false") return false;
  return undefined;
}

export async function WorkspaceContent({
  children,
  gatewayUnavailable = false,
}: Readonly<{
  children: React.ReactNode;
  gatewayUnavailable?: boolean;
}>) {
  const cookieStore = await cookies();
  const initialSidebarOpen = parseSidebarOpenCookie(
    cookieStore.get("sidebar_state")?.value,
  );

  return (
    <QueryClientProvider>
      <UserPreferencesBoundary>
        <ExtensionPageBootstrap />
        <SidebarProvider
          data-cvci-workspace=""
          className="cvci-workspace-shell"
          style={{ "--sidebar-width": "14.5rem" } as React.CSSProperties}
          defaultOpen={initialSidebarOpen}
        >
          <WorkspaceSidebar />
          <SidebarInset className="min-w-0">
            <GatewayOfflineBanner gatewayUnavailable={gatewayUnavailable} />
            <ModelLoadErrorBanner gatewayUnavailable={gatewayUnavailable} />
            <WorkspaceBrandHeader />
            <div className="cvci-workspace-body">
              <AssistantDisplayBoundary
                cvciDeployment={Boolean(process.env.CVCI_LOGIN_ORIGIN)}
              >
                {children}
              </AssistantDisplayBoundary>
            </div>
          </SidebarInset>
        </SidebarProvider>
        <CommandPalette />
        <SettingsDialogHost />
        <WorkspaceSettingsDeepLink />
        <Toaster position="top-center" />
      </UserPreferencesBoundary>
    </QueryClientProvider>
  );
}
