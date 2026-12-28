import { createBrowserRouter, Navigate } from "react-router";
import { AuthGate } from "../features/auth/components/AuthGate";
import { AuthLayout } from "../features/auth/components/AuthLayout";
import { LoginPage } from "../features/auth/pages/LoginPage";
import { RecoveryCodesPage } from "../features/auth/pages/RecoveryCodesPage";
import { RecoveryPage } from "../features/auth/pages/RecoveryPage";
import { SetupPage } from "../features/auth/pages/SetupPage";
import { VerifyPage } from "../features/auth/pages/VerifyPage";
import { DashboardPage } from "../features/dashboard/DashboardPage";
import { ConversationsPage } from "../features/conversations/ConversationsPage";

export const router = createBrowserRouter([
  { path: "/", element: <Navigate replace to="/conversations" /> },
  {
    path: "/conversations/:conversationId?",
    element: <AuthGate screen="conversations"><ConversationsPage /></AuthGate>,
  },
  { path: "/dashboard", element: <AuthGate screen="dashboard"><DashboardPage /></AuthGate> },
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
