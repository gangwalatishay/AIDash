import { useMutation } from "@tanstack/react-query";
import clsx from "clsx";
import {
  Bell,
  CalendarClock,
  ClipboardCheck,
  ChevronsUpDown,
  Database,
  LayoutDashboard,
  LogOut,
  Menu as MenuIcon,
  Moon,
  Plus,
  Settings,
  Sun,
  Upload,
  Users,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { api } from "../lib/api";
import { queryClient, useMe, useOrg, useOrgId, useOrgPath, useRole, useTheme } from "../lib/session";
import { Callout, ErrorState, IconButton, Menu, Skeleton, toast } from "./ui";

export function Logo({ className }: { className?: string }) {
  return (
    <span className={clsx("inline-flex items-center gap-2 font-semibold tracking-tight text-ink", className)}>
      <svg viewBox="0 0 32 32" className="size-6" aria-hidden>
        <rect width="32" height="32" rx="8" className="fill-ink" />
        <rect x="8" y="17" width="4" height="7" rx="1.5" fill="#338ced" />
        <rect x="14" y="12" width="4" height="12" rx="1.5" fill="#e76624" />
        <rect x="20" y="8" width="4" height="16" rx="1.5" fill="#00a888" />
      </svg>
      AIDash
    </span>
  );
}

function NavItem({ to, icon: Icon, label, end }: { to: string; icon: typeof Database; label: string; end?: boolean }) {
  return (
    <NavLink
      to={to}
      end={end}
      className={({ isActive }) =>
        clsx(
          "flex h-8 items-center gap-2.5 rounded-md px-2.5 text-[13px] font-medium transition-colors",
          isActive ? "bg-panel text-ink shadow-sm ring-1 ring-line" : "text-ink-2 hover:bg-muted/60 hover:text-ink",
        )
      }
    >
      <Icon className="size-4 shrink-0" aria-hidden />
      {label}
    </NavLink>
  );
}

export function ThemeToggle() {
  const [dark, setDark] = useTheme();
  return (
    <IconButton label={dark ? "Switch to light theme" : "Switch to dark theme"} onClick={() => setDark(!dark)}>
      {dark ? <Sun className="size-4" /> : <Moon className="size-4" />}
    </IconButton>
  );
}

function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  const p = useOrgPath();
  const orgId = useOrgId();
  const nav = useNavigate();
  const me = useMe().data;
  const { data: org } = useOrg();
  const { can } = useRole();
  const logout = useMutation({
    mutationFn: () => api("/api/auth/logout", { method: "POST" }),
    onSettled: () => {
      queryClient.clear();
      nav("/login");
    },
  });
  return (
    <nav aria-label="Main" className="flex h-full flex-col gap-4 p-3" onClick={(e) => (e.target as HTMLElement).closest("a") && onNavigate?.()}>
      <div className="flex items-center justify-between px-1 pt-1">
        <Logo />
        <ThemeToggle />
      </div>
      <Menu
        align="left"
        trigger={(t) => (
          <button {...t} type="button" className="flex h-10 w-full items-center gap-2 rounded-lg border border-line bg-panel px-2.5 text-left shadow-sm hover:bg-subtle">
            <span className="flex size-6 shrink-0 items-center justify-center rounded-md bg-accent text-[11px] font-semibold text-white">{org?.organization.name.slice(0, 1).toUpperCase() ?? "·"}</span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[13px] font-medium text-ink">{org?.organization.name ?? "Loading…"}</span>
              <span className="block text-[11px] capitalize text-ink-3">{org?.organization.role}</span>
            </span>
            <ChevronsUpDown className="size-3.5 text-ink-3" aria-hidden />
          </button>
        )}
        items={[
          ...(me?.organizations ?? []).map((o) => ({ label: o.name, onSelect: () => nav(`/app/${o.id}`), disabled: o.id === orgId })),
          "sep" as const,
          { label: "Create organization", icon: <Plus className="size-3.5" />, onSelect: () => nav("/onboarding") },
        ]}
      />
      <div className="space-y-0.5">
        <NavItem to={p()} end icon={LayoutDashboard} label="Overview" />
        <NavItem to={p("/dashboards")} icon={LayoutDashboard} label="Dashboards" />
        <NavItem to={p("/datasets")} icon={Database} label="Datasets" />
        {can("editor") && <NavItem to={p("/upload")} icon={Upload} label="Upload" />}
      </div>
      <div className="space-y-0.5">
        <div className="px-2.5 pb-1 text-[11px] font-medium uppercase tracking-wider text-ink-3">Automation</div>
        <NavItem to={p("/alerts")} icon={Bell} label="Alerts" />
        <NavItem to={p("/reports")} icon={CalendarClock} label="Scheduled reports" />
        <NavItem to={p("/actions")} icon={ClipboardCheck} label="Actions" />
      </div>
      <div className="space-y-0.5">
        <div className="px-2.5 pb-1 text-[11px] font-medium uppercase tracking-wider text-ink-3">Organization</div>
        <NavItem to={p("/team")} icon={Users} label="Team" />
        <NavItem to={p("/settings")} icon={Settings} label="Settings" />
      </div>
      <div className="mt-auto flex items-center gap-2 rounded-lg px-1.5 py-1">
        <span className="flex size-7 items-center justify-center rounded-full bg-muted text-[12px] font-medium text-ink-2">{(me?.user.name || me?.user.email || "?").slice(0, 1).toUpperCase()}</span>
        <div className="min-w-0 flex-1">
          <div className="truncate text-[12px] font-medium text-ink">{me?.user.name || "Account"}</div>
          <div className="truncate text-[11px] text-ink-3">{me?.user.email}</div>
        </div>
        <IconButton label="Sign out" onClick={() => logout.mutate()}>
          <LogOut className="size-4" />
        </IconButton>
      </div>
    </nav>
  );
}

export function AppShell() {
  const { error, isLoading, refetch } = useOrg();
  const me = useMe().data;
  const [open, setOpen] = useState(false);
  const loc = useLocation();
  useEffect(() => setOpen(false), [loc.pathname]);
  const resend = useMutation({
    mutationFn: () => api("/api/auth/resend-verification", { method: "POST" }),
    onSuccess: () => toast.success("Verification email sent."),
  });
  return (
    <div className="flex h-full">
      <aside className="hidden w-60 shrink-0 border-r border-line bg-subtle/70 lg:block">
        <Sidebar />
      </aside>
      {open && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 bg-black/30" onClick={() => setOpen(false)} aria-hidden />
          <aside className="absolute inset-y-0 left-0 w-64 border-r border-line bg-bg">
            <Sidebar onNavigate={() => setOpen(false)} />
          </aside>
        </div>
      )}
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex h-12 items-center gap-2 border-b border-line px-3 lg:hidden">
          <IconButton label={open ? "Close menu" : "Open menu"} onClick={() => setOpen((o) => !o)}>
            {open ? <X className="size-4" /> : <MenuIcon className="size-4" />}
          </IconButton>
          <Logo />
        </div>
        <main id="main" className="min-h-0 flex-1 overflow-y-auto">
          {me && !me.user.email_verified && (
            <div className="border-b border-line bg-accent-soft/50 px-6 py-2 text-[12px] text-ink-2">
              Please verify your email address ({me.user.email}).{" "}
              <button type="button" className="font-medium text-accent underline-offset-2 hover:underline" onClick={() => resend.mutate()} disabled={resend.isPending}>
                Resend verification email
              </button>
            </div>
          )}
          {isLoading ? (
            <div className="mx-auto max-w-6xl space-y-4 p-8">
              <Skeleton className="h-7 w-64" />
              <Skeleton className="h-40 w-full" />
            </div>
          ) : error ? (
            <div className="mx-auto max-w-lg p-10">
              <Callout tone="critical" title="We couldn't open this organization">
                It may not exist, or you may no longer be a member.
              </Callout>
              <ErrorState error={error} onRetry={() => refetch()} />
            </div>
          ) : (
            <Outlet />
          )}
        </main>
      </div>
    </div>
  );
}

export function PageContainer({ children, wide }: { children: React.ReactNode; wide?: boolean }) {
  return <div className={clsx("mx-auto w-full px-4 py-6 sm:px-6 lg:px-8 lg:py-8", wide ? "max-w-[1600px]" : "max-w-6xl")}>{children}</div>;
}
