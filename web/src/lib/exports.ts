import { toast } from "../components/ui";
import { api, errorMessage } from "./api";
import type { ExportJob, Filter } from "./types";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function download(url: string) {
  const a = document.createElement("a");
  a.href = url;
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/** Creates an export job, polls until it is ready (or fails), then downloads it. */
export async function runExport(
  create: () => Promise<{ export: ExportJob }>,
  poll: (id: string) => Promise<{ export: ExportJob }>,
  label: string,
): Promise<void> {
  const id = toastId(label);
  try {
    let e = (await create()).export;
    const started = Date.now();
    while (e.status === "queued" || e.status === "running") {
      if (Date.now() - started > 180_000) throw new Error("The export is taking longer than expected. Try again in a minute.");
      await sleep(Math.min(2500, 600 + (Date.now() - started) / 10));
      e = (await poll(e.id)).export;
    }
    if (e.status !== "ready" || !e.download_url) throw new Error(e.error || "The export failed.");
    download(e.download_url);
    toast.success(`${label} is ready — downloading ${e.filename ?? ""}`);
  } catch (err) {
    toast.error(`${label} failed: ${errorMessage(err)}`);
  } finally {
    void id;
  }
}

function toastId(label: string) {
  toast.info(`Preparing ${label}…`);
  return label;
}

export function exportInternal(orgId: string, body: { format: string; dashboard_id?: string; dataset_id?: string; widget_id?: string; filters?: Filter[]; use_draft?: boolean }, label: string) {
  return runExport(
    () => api(`/api/orgs/${orgId}/exports`, { body }),
    (id) => api(`/api/orgs/${orgId}/exports/${id}`),
    label,
  );
}

export function exportPublic(token: string, access: string | null, body: { format: string; widget_id?: string; filters?: Filter[] }, label: string) {
  const headers: Record<string, string> = access ? { "X-Share-Access": access } : {};
  const base = `/api/public/shares/${encodeURIComponent(token)}/exports`;
  return runExport(
    () => api(base, { body, headers }),
    (id) => api(`${base}/${id}`, { headers }),
    label,
  );
}
