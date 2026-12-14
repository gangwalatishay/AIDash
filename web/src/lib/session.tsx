import { QueryClient, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Navigate, useLocation, useParams } from "react-router-dom";
import { Spinner } from "../components/ui";
import { ApiError, api } from "./api";
import type { Me, Organization, Role, Workspace } from "./types";

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      refetchOnWindowFocus: false,
      retry: (n, e) => !(e instanceof ApiError && e.status >= 400 && e.status < 500) && n < 2,
    },
  },
});

export function useMe() {
  return useQuery<Me | null>({
    queryKey: ["me"],
    queryFn: async () => {
      try {
        return await api<Me>("/api/auth/me");
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) return null;
        throw e;
      }
    },
    staleTime: 60_000,
  });
}

export function useOrgId(): string {
  const { orgId } = useParams();
  return orgId as string;
}

export function useOrg() {
  const orgId = useOrgId();
  return useQuery<{ organization: Organization; workspaces: Workspace[]; capabilities?: { email: boolean; ai_narrative: boolean; ai_analyst?: boolean; inbound_email: boolean; malware_scan?: boolean; max_upload_mb?: number } }>({
    queryKey: ["org", orgId],
    queryFn: () => api(`/api/orgs/${orgId}`),
    enabled: !!orgId,
  });
}

const RANK: Record<Role, number> = { viewer: 0, editor: 1, admin: 2 };

export function useRole(): { role: Role | undefined; can: (r: Role) => boolean } {
  const { data } = useOrg();
  const role = data?.organization.role;
  return { role, can: (r) => !!role && RANK[role] >= RANK[r] };
}

/** Base path helper: `p("/datasets")` -> `/app/<org>/datasets`. */
export function useOrgPath() {
  const orgId = useOrgId();
  return (path = "") => `/app/${orgId}${path}`;
}

export function RequireAuth({ children }: { children: React.ReactNode }) {
  const { data, isLoading } = useMe();
  const loc = useLocation();
  if (isLoading) return <FullPageSpinner />;
  if (!data) return <Navigate to={`/login?next=${encodeURIComponent(loc.pathname + loc.search)}`} replace />;
  return <>{children}</>;
}

export function FullPageSpinner() {
  return (
    <div className="flex h-full items-center justify-center">
      <Spinner className="size-5" />
    </div>
  );
}

/* ------------------------------------------------------------------ theme */

export function useTheme(): [boolean, (dark: boolean) => void] {
  const [dark, setDark] = useState(() => document.documentElement.classList.contains("dark"));
  useEffect(() => {
    const obs = new MutationObserver(() => setDark(document.documentElement.classList.contains("dark")));
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    return () => obs.disconnect();
  }, []);
  return [
    dark,
    (d: boolean) => {
      document.documentElement.classList.toggle("dark", d);
      try {
        localStorage.setItem("aidash-theme", d ? "dark" : "light");
      } catch {
        /* private mode */
      }
    },
  ];
}

export function safeNext(next: string | null): string {
  // only allow same-site relative paths (prevents open redirects)
  if (next && next.startsWith("/") && !next.startsWith("//") && !next.startsWith("/\\")) return next;
  return "/app";
}
