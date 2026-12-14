import { lazy, Suspense, type ReactNode } from "react";
import { createBrowserRouter, Navigate, Outlet, RouterProvider, useRouteError } from "react-router-dom";
import { AppShell } from "./components/AppShell";
import { ErrorState } from "./components/ui";
import { FullPageSpinner, RequireAuth } from "./lib/session";

const named = <T,>(load: () => Promise<T>, name: keyof T) => lazy(() => load().then((m) => ({ default: m[name] as React.ComponentType<any> })));

const auth = () => import("./pages/AuthPages");
const home = () => import("./pages/HomePages");
const LoginPage = named(auth, "LoginPage");
const RegisterPage = named(auth, "RegisterPage");
const ForgotPasswordPage = named(auth, "ForgotPasswordPage");
const ResetPasswordPage = named(auth, "ResetPasswordPage");
const VerifyEmailPage = named(auth, "VerifyEmailPage");
const InvitePage = named(auth, "InvitePage");
const OnboardingPage = named(auth, "OnboardingPage");
const AppRedirect = named(auth, "AppRedirect");
const LandingPage = named(home, "LandingPage");
const OverviewPage = named(home, "OverviewPage");
const DashboardsPage = named(home, "DashboardsPage");
const NotFoundPage = named(home, "NotFoundPage");
const DashboardPage = named(() => import("./pages/DashboardPage"), "DashboardPage");
const UploadCenterPage = named(() => import("./pages/UploadPages"), "UploadCenterPage");
const UploadDetailPage = named(() => import("./pages/UploadPages"), "UploadDetailPage");
const DatasetsPage = named(() => import("./pages/DatasetPages"), "DatasetsPage");
const DatasetDetailPage = named(() => import("./pages/DatasetPages"), "DatasetDetailPage");
const AlertsPage = named(() => import("./pages/AutomationPages"), "AlertsPage");
const ReportsPage = named(() => import("./pages/AutomationPages"), "ReportsPage");
const ActionsPage = named(() => import("./pages/ActionsPages"), "ActionsPage");
const TeamPage = named(() => import("./pages/TeamSettingsPages"), "TeamPage");
const SettingsPage = named(() => import("./pages/TeamSettingsPages"), "SettingsPage");
const PublicSharePage = named(() => import("./pages/SharePages"), "PublicSharePage");
const EmbedPage = named(() => import("./pages/SharePages"), "EmbedPage");

function S({ children }: { children: ReactNode }) {
  return <Suspense fallback={<FullPageSpinner />}>{children}</Suspense>;
}

function RouteError() {
  const err = useRouteError();
  const chunk = err instanceof Error && /dynamically imported module|Loading chunk/i.test(err.message);
  return (
    <div className="mx-auto max-w-md p-10">
      <ErrorState error={chunk ? "A new version of the app is available. Reload to continue." : err} onRetry={() => window.location.reload()} />
    </div>
  );
}

export const router = createBrowserRouter([
  {
    errorElement: <RouteError />,
    element: <S><Outlet /></S>,
    children: [
      { path: "/", element: <LandingPage /> },
      { path: "/login", element: <LoginPage /> },
      { path: "/register", element: <RegisterPage /> },
      { path: "/forgot-password", element: <ForgotPasswordPage /> },
      { path: "/reset-password", element: <ResetPasswordPage /> },
      { path: "/verify-email", element: <VerifyEmailPage /> },
      { path: "/invite", element: <InvitePage /> },
      { path: "/onboarding", element: <OnboardingPage /> },
      { path: "/s/:token", element: <PublicSharePage /> },
      { path: "/embed/:token", element: <EmbedPage /> },
      { path: "/app", element: <RequireAuth><AppRedirect /></RequireAuth> },
      {
        path: "/app/:orgId",
        element: <RequireAuth><AppShell /></RequireAuth>,
        children: [
          { index: true, element: <S><OverviewPage /></S> },
          { path: "dashboards", element: <S><DashboardsPage /></S> },
          { path: "dashboards/:dashboardId", element: <S><DashboardPage /></S> },
          { path: "upload", element: <S><UploadCenterPage /></S> },
          { path: "uploads/:uploadId", element: <S><UploadDetailPage /></S> },
          { path: "datasets", element: <S><DatasetsPage /></S> },
          { path: "datasets/:datasetId/:tab?", element: <S><DatasetDetailPage /></S> },
          { path: "alerts", element: <S><AlertsPage /></S> },
          { path: "reports", element: <S><ReportsPage /></S> },
          { path: "actions", element: <S><ActionsPage /></S> },
          { path: "team", element: <S><TeamPage /></S> },
          { path: "settings", element: <S><SettingsPage /></S> },
          { path: "*", element: <S><NotFoundPage /></S> },
        ],
      },
      { path: "/app/*", element: <Navigate to="/app" replace /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
]);

export function App() {
  return <RouterProvider router={router} />;
}
