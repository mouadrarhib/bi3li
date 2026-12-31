import { createBrowserRouter, Navigate } from "react-router";
import { Spinner } from "../components/ui/Spinner";
import { AuthGate } from "../features/auth/components/AuthGate";
import { AuthLayout } from "../features/auth/components/AuthLayout";
import { LoginPage } from "../features/auth/pages/LoginPage";
import { RecoveryCodesPage } from "../features/auth/pages/RecoveryCodesPage";
import { RecoveryPage } from "../features/auth/pages/RecoveryPage";
import { SetupPage } from "../features/auth/pages/SetupPage";
import { VerifyPage } from "../features/auth/pages/VerifyPage";
import { DashboardPage } from "../features/dashboard/DashboardPage";
import { ConversationsPage } from "../features/conversations/ConversationsPage";
import { WorkspaceOutbox } from "../features/conversations/WorkspaceOutbox";

export const router = createBrowserRouter([
  { path: "/", element: <Navigate replace to="/conversations" /> },
  {
    element: <WorkspaceOutbox />,
    children: [
      {
        path: "/conversations/:conversationId?",
        element: <AuthGate screen="conversations"><ConversationsPage /></AuthGate>,
      },
      { path: "/dashboard", element: <AuthGate screen="dashboard"><DashboardPage /></AuthGate> },
      {
        path: "/administration",
        hydrateFallbackElement: <Spinner label="Loading administration" />,
        lazy: async () => {
          const { AdministrationPage } = await import("../features/administration/AdministrationPage");
          return { element: <AuthGate screen="administration"><AdministrationPage /></AuthGate> };
        },
      },
      {
        path: "/operations",
        hydrateFallbackElement: <Spinner label="Loading operations" />,
        lazy: async () => {
          const { OperationsPage } = await import("../features/operations/OperationsPage");
          return { element: <AuthGate screen="operations"><OperationsPage /></AuthGate> };
        },
      },
      {
        path: "/pilotage",
        hydrateFallbackElement: <Spinner label="Chargement du pilotage" />,
        lazy: async () => {
          const { CommercialPage } = await import("../features/commercial/CommercialPage");
          return { element: <AuthGate screen="commercial"><CommercialPage /></AuthGate> };
        },
      },
      {
        path: "/resources/:resourceId?",
        hydrateFallbackElement: <Spinner label="Loading resources" />,
        lazy: async () => {
          const { ResourcesPage } = await import("../features/resources/ResourcesPage");
          return { element: <AuthGate screen="resources"><ResourcesPage /></AuthGate> };
        },
      },
    ],
  },
  {
    element: <AuthLayout />,
    children: [
      { path: "/auth", element: <Navigate replace to="/auth/login" /> },
      { path: "/auth/login", element: <AuthGate screen="login"><LoginPage /></AuthGate> },
      { path: "/auth/setup", element: <AuthGate screen="setup"><SetupPage /></AuthGate> },
      { path: "/auth/verify", element: <AuthGate screen="verify"><VerifyPage /></AuthGate> },
      { path: "/auth/recovery-codes", element: <AuthGate screen="codes"><RecoveryCodesPage /></AuthGate> },
      { path: "/auth/recovery", element: <AuthGate screen="recovery"><RecoveryPage /></AuthGate> },
    ],
  },
]);
