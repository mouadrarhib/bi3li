import { RouterProvider } from "react-router/dom";
import { AuthProvider } from "../features/auth/components/AuthProvider";
import { router } from "./router";

export function AppProviders() {
  return (
    <AuthProvider>
      <RouterProvider router={router} />
    </AuthProvider>
  );
}
