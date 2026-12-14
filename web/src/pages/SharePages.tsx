import { useMutation, useQuery } from "@tanstack/react-query";
import { Download, Lock } from "lucide-react";
import { useMemo, useState } from "react";
import { useParams } from "react-router-dom";
import { Logo, ThemeToggle } from "../components/AppShell";
import { Button, Callout, ErrorState, Field, Input, Menu, Skeleton } from "../components/ui";
import { Canvas, useInteraction } from "../dashboard/Canvas";
import { FilterBar } from "../dashboard/FilterBar";
import { globalFilters, publicSource } from "../dashboard/model";
import { ApiError, api, errorMessage } from "../lib/api";
import { exportPublic } from "../lib/exports";
import { formatDateTime } from "../lib/format";
import type { DashboardConfig } from "../lib/types";

interface PublicShare {
  requires_password: boolean;
  kind: "public" | "embed";
  dashboard?: { id: string; name: string; description: string; config: DashboardConfig; published_at: string | null; dataset_name: string; organization: string; data_as_of: string | null };
  permissions?: { export: boolean; underlying_data: boolean };
}

const ACCESS_KEY = (token: string) => `aidash-share-access:${token.slice(0, 16)}`;

function SharedView({ embed }: { embed: boolean }) {
  const { token = "" } = useParams();
  // the access grant is kept for this browser tab only
  const [access, setAccess] = useState<string | null>(() => sessionStorage.getItem(ACCESS_KEY(token)));
  const [password, setPassword] = useState("");
  const q = useQuery<PublicShare>({
    queryKey: ["public-share", token, access],
    queryFn: () => api(`/api/public/shares/${encodeURIComponent(token)}`, { headers: access ? { "X-Share-Access": access } : {} }),
    retry: false,
    staleTime: 5 * 60_000,
  });
  const unlock = useMutation({
    mutationFn: () => api<{ access: string }>(`/api/public/shares/${encodeURIComponent(token)}/unlock`, { body: { password } }),
    onSuccess: (r) => {
      sessionStorage.setItem(ACCESS_KEY(token), r.access);
      setAccess(r.access);
    },
  });
  const d = q.data?.dashboard;
  const source = useMemo(() => publicSource(token, access, !!q.data?.permissions?.underlying_data), [token, access, q.data?.permissions?.underlying_data]);
  const ix = useInteraction();

  const shell = (children: React.ReactNode) => (
    <div className="min-h-full bg-bg">
      {!embed && (
        <header className="flex items-center justify-between border-b border-line px-4 py-3 sm:px-6">
          <Logo />
          <ThemeToggle />
        </header>
      )}
      {children}
    </div>
  );

  if (q.isLoading) return shell(<div className="space-y-4 p-6"><Skeleton className="h-7 w-72" /><Skeleton className="h-80" /></div>);
  if (q.error) {
    const gone = q.error instanceof ApiError && (q.error.status === 404 || q.error.status === 410 || q.error.status === 403);
    return shell(
      <div className="mx-auto max-w-md p-10">
        {gone ? <Callout tone="warning" title="This link isn't available">It may have expired, been revoked, or can't be embedded on this site. Ask the person who shared it for a new link.</Callout> : <ErrorState error={q.error} onRetry={() => q.refetch()} />}
      </div>,
    );
  }
  if (q.data?.requires_password)
    return shell(
      <div className="mx-auto max-w-sm px-4 py-16">
        <div className="mb-4 flex size-10 items-center justify-center rounded-full bg-subtle"><Lock className="size-5 text-ink-2" aria-hidden /></div>
        <h1 className="text-[18px] font-semibold">This dashboard is password protected</h1>
        <p className="mt-1 text-[13px] text-ink-3">Enter the password you were given.</p>
        <form className="mt-5 space-y-3" onSubmit={(e) => { e.preventDefault(); unlock.mutate(); }}>
          <Field label="Password">{(id) => <Input id={id} type="password" autoFocus required value={password} onChange={(e) => setPassword(e.target.value)} />}</Field>
          {unlock.error && <Callout tone="critical">{errorMessage(unlock.error)}</Callout>}
          <Button type="submit" variant="primary" className="w-full" loading={unlock.isPending}>View dashboard</Button>
        </form>
      </div>,
    );
  if (!d) return shell(<div className="p-10"><ErrorState error="Dashboard unavailable" /></div>);

  const cfg = d.config;
  const filters = globalFilters(cfg, ix.controls, ix.cross);
  return shell(
    <main className={embed ? "p-3" : "p-4 sm:p-6"}>
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 className="truncate text-[18px] font-semibold tracking-tight">{d.name}</h1>
          <p className="text-[12px] text-ink-3">{d.organization} · {d.dataset_name}{d.data_as_of ? ` · data as of ${formatDateTime(d.data_as_of)}` : ""}</p>
        </div>
        {q.data?.permissions?.export && (
          <Menu
            trigger={(t) => <Button {...t} icon={<Download className="size-3.5" />}>Export</Button>}
            items={[
              { label: "PDF", onSelect: () => exportPublic(token, access, { format: "pdf", filters }, "PDF") },
              { label: "PowerPoint (PPTX)", onSelect: () => exportPublic(token, access, { format: "pptx", filters }, "PowerPoint") },
            ]}
          />
        )}
      </div>
      {cfg.filters.length > 0 && (
        <div className="mb-4">
          <FilterBar controls={cfg.filters} values={ix.controls} onChange={ix.setControl} cross={ix.cross} onClearCross={(i) => ix.setCross(ix.cross.filter((_, j) => j !== i))} onReset={ix.reset} source={source} />
        </div>
      )}
      <Canvas
        cfg={cfg}
        source={source}
        ix={ix}
        onExport={q.data?.permissions?.export ? (w, fmt, f) => exportPublic(token, access, { format: fmt, widget_id: w.id, filters: f }, `${w.title} ${fmt.toUpperCase()}`) : undefined}
      />
      {!embed && <p className="mt-8 text-center text-[11px] text-ink-3">Shared with AIDash · read-only view</p>}
    </main>,
  );
}

export function PublicSharePage() {
  return <SharedView embed={false} />;
}

export function EmbedPage() {
  return <SharedView embed />;
}
