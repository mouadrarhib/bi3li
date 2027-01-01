import { RouterProvider } from "react-router/dom";
import { useWorkspaceViewport } from "../components/workspace/useWorkspaceViewport";
import { AuthProvider } from "../features/auth/components/AuthProvider";
import { router } from "./router";

export function AppProviders() {
  useWorkspaceViewport();
  return (
    <AuthProvider>
      <RouterProvider router={router} />
    </AuthProvider>
  );
}
