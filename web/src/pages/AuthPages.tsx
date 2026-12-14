import { useMutation, useQuery } from "@tanstack/react-query";
import { CheckCircle2 } from "lucide-react";
import { type FormEvent, type ReactNode, useEffect, useState } from "react";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { Logo, ThemeToggle } from "../components/AppShell";
import { Button, Callout, Field, Input, Spinner, toast } from "../components/ui";
import { ApiError, api, errorMessage } from "../lib/api";
import { queryClient, safeNext, useMe } from "../lib/session";
import type { Me } from "../lib/types";

export function AuthLayout({ title, subtitle, children, footer }: { title: ReactNode; subtitle?: ReactNode; children: ReactNode; footer?: ReactNode }) {
  return (
    <div className="flex min-h-full flex-col">
      <header className="flex items-center justify-between px-6 py-5">
        <Link to="/" aria-label="AIDash home"><Logo /></Link>
        <ThemeToggle />
      </header>
      <main className="flex flex-1 items-start justify-center px-4 pt-[6vh] pb-16">
        <div className="w-full max-w-sm">
          <h1 className="text-[22px] font-semibold tracking-tight">{title}</h1>
          {subtitle && <p className="mt-1.5 text-[13px] text-ink-3">{subtitle}</p>}
          <div className="mt-6">{children}</div>
          {footer && <div className="mt-6 text-center text-[13px] text-ink-3">{footer}</div>}
        </div>
      </main>
    </div>
  );
}

const OAUTH_ERRORS: Record<string, string> = {
  oauth_state: "The sign-in attempt expired. Please try again.",
  oauth_exchange: "We couldn't complete sign-in with that provider.",
  oauth_email: "That account didn't share an email address.",
  oauth_unverified: "That provider hasn't verified your email address.",
  oauth_disabled: "That sign-in method isn't configured.",
};

function OAuthButtons({ next }: { next: string }) {
  const q = useQuery<{ providers: string[] }>({ queryKey: ["providers"], queryFn: () => api("/api/auth/providers"), staleTime: Infinity });
  const LABELS: Record<string, string> = { google: "Google", microsoft: "Microsoft" };
  if (!q.data?.providers.length) return null;
  return (
    <>
      <div className="space-y-2">
        {q.data.providers.map((p) => (
          <a key={p} href={`/api/auth/oidc/${p}/start?next=${encodeURIComponent(next)}`} className="flex h-10 w-full items-center justify-center rounded-lg border border-line bg-panel text-[13px] font-medium hover:bg-subtle">
            Continue with {LABELS[p] ?? p}
          </a>
        ))}
      </div>
      <div className="my-5 flex items-center gap-3 text-[11px] uppercase tracking-wider text-ink-3">
        <div className="h-px flex-1 bg-line" />
        or
        <div className="h-px flex-1 bg-line" />
      </div>
    </>
  );
}

function afterAuth(me: Me | null | undefined, next: string | null): string {
  if (next && next !== "/app") return safeNext(next);
  if (!me?.organizations.length) return "/onboarding";
  return `/app/${me.organizations[0].id}`;
}

export function LoginPage() {
  const [params] = useSearchParams();
  const nav = useNavigate();
  const me = useMe();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [mfaToken, setMfaToken] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [useRecovery, setUseRecovery] = useState(false);
  const finish = async () => {
    const m = await queryClient.fetchQuery({ queryKey: ["me"], queryFn: () => api<Me>("/api/auth/me"), staleTime: 0 /* the cached "signed out" answer is stale now */ });
    nav(afterAuth(m, params.get("next")), { replace: true });
  };
  const login = useMutation({
    mutationFn: () => api<{ mfa_required?: boolean; mfa_token?: string }>("/api/auth/login", { body: { email, password } }),
    onSuccess: async (r) => {
      if (r.mfa_required && r.mfa_token) {
        setMfaToken(r.mfa_token);
        return;
      }
      await finish();
    },
  });
  const second = useMutation({
    mutationFn: () => api<{ recovery_codes_left: number }>("/api/auth/login/mfa", {
      body: { mfa_token: mfaToken, ...(useRecovery ? { recovery_code: code } : { code }) },
    }),
    onSuccess: async (r) => {
      if (useRecovery) toast.info(`Signed in with a recovery code. ${r.recovery_codes_left} left — create new ones in Settings if you're running low.`);
      await finish();
    },
    onError: (e) => {
      if (e instanceof ApiError && /expired/i.test(errorMessage(e))) setMfaToken(null);
    },
  });
  if (me.data) return <Navigate to={afterAuth(me.data, params.get("next"))} replace />;
  const oauthErr = params.get("error");
  if (mfaToken)
    return (
      <AuthLayout title="Two-step verification" subtitle={useRecovery ? "Enter one of your saved recovery codes." : "Enter the 6-digit code from your authenticator app."}>
        <form className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); second.mutate(); }}>
          <Field label={useRecovery ? "Recovery code" : "Authentication code"}>
            {(id) => (
              <Input id={id} autoFocus required autoComplete="one-time-code" inputMode={useRecovery ? "text" : "numeric"}
                     placeholder={useRecovery ? "xxxxx-xxxxx" : "123456"} maxLength={useRecovery ? 40 : 8}
                     value={code} onChange={(e) => setCode(e.target.value)} className="tabular tracking-widest" />
            )}
          </Field>
          {second.error && <Callout tone="critical">{errorMessage(second.error)}</Callout>}
          <Button type="submit" variant="primary" size="lg" className="w-full" loading={second.isPending}>Verify</Button>
          <div className="flex justify-between text-[12px]">
            <button type="button" className="text-ink-3 hover:text-ink" onClick={() => { setUseRecovery((v) => !v); setCode(""); second.reset(); }}>
              {useRecovery ? "Use your authenticator app" : "Use a recovery code"}
            </button>
            <button type="button" className="text-ink-3 hover:text-ink" onClick={() => { setMfaToken(null); setCode(""); setPassword(""); }}>Start over</button>
          </div>
        </form>
      </AuthLayout>
    );
  return (
    <AuthLayout title="Welcome back" subtitle="Sign in to your workspace." footer={<>New to AIDash? <Link className="font-medium text-ink hover:underline" to={`/register${params.get("next") ? `?next=${encodeURIComponent(params.get("next")!)}` : ""}`}>Create an account</Link></>}>
      {oauthErr && <div className="mb-4"><Callout tone="critical">{OAUTH_ERRORS[oauthErr] ?? "Sign-in failed."}</Callout></div>}
      <OAuthButtons next={safeNext(params.get("next"))} />
      <form className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); login.mutate(); }}>
        <Field label="Email">{(id) => <Input id={id} type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} autoFocus />}</Field>
        <Field label={<span className="flex justify-between">Password <Link to="/forgot-password" className="font-normal text-ink-3 hover:text-ink">Forgot?</Link></span>}>
          {(id) => <Input id={id} type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />}
        </Field>
        {login.error && <Callout tone="critical">{errorMessage(login.error)}</Callout>}
        <Button type="submit" variant="primary" size="lg" className="w-full" loading={login.isPending}>Sign in</Button>
      </form>
    </AuthLayout>
  );
}

export function RegisterPage() {
  const [params] = useSearchParams();
  const nav = useNavigate();
  const [name, setName] = useState("");
  const [email, setEmail] = useState(params.get("email") ?? "");
  const [password, setPassword] = useState("");
  const reg = useMutation({
    mutationFn: () => api("/api/auth/register", { body: { name, email, password } }),
    onSuccess: async () => {
      const m = await queryClient.fetchQuery({ queryKey: ["me"], queryFn: () => api<Me>("/api/auth/me"), staleTime: 0 /* the cached "signed out" answer is stale now */ });
      nav(afterAuth(m, params.get("next")), { replace: true });
    },
  });
  const weak = password.length > 0 && password.length < 10;
  return (
    <AuthLayout title="Create your account" subtitle="Turn spreadsheets into live dashboards in minutes." footer={<>Already have an account? <Link className="font-medium text-ink hover:underline" to={`/login${params.get("next") ? `?next=${encodeURIComponent(params.get("next")!)}` : ""}`}>Sign in</Link></>}>
      <OAuthButtons next={safeNext(params.get("next"))} />
      <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); reg.mutate(); }}>
        <Field label="Full name">{(id) => <Input id={id} autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} autoFocus />}</Field>
        <Field label="Work email">{(id) => <Input id={id} type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />}</Field>
        <Field label="Password" hint="At least 10 characters, mixing letters with numbers or symbols." error={weak ? "Use at least 10 characters." : null}>
          {(id) => <Input id={id} type="password" autoComplete="new-password" required value={password} onChange={(e) => setPassword(e.target.value)} aria-invalid={weak} />}
        </Field>
        {reg.error && <Callout tone="critical">{errorMessage(reg.error)}</Callout>}
        <Button type="submit" variant="primary" size="lg" className="w-full" loading={reg.isPending}>Create account</Button>
        <p className="text-center text-[11px] text-ink-3">Your files are encrypted at rest and never used to train AI models.</p>
      </form>
    </AuthLayout>
  );
}

export function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const m = useMutation({ mutationFn: () => api("/api/auth/forgot-password", { body: { email } }) });
  return (
    <AuthLayout title="Reset your password" subtitle="We'll email you a link to choose a new password." footer={<Link to="/login" className="hover:text-ink">Back to sign in</Link>}>
      {m.isSuccess ? (
        <Callout tone="good" title="Check your inbox">If an account exists for {email}, a reset link is on its way. It expires in 1 hour.</Callout>
      ) : (
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); m.mutate(); }}>
          <Field label="Email">{(id) => <Input id={id} type="email" required autoFocus value={email} onChange={(e) => setEmail(e.target.value)} />}</Field>
          {m.error && <Callout tone="critical">{errorMessage(m.error)}</Callout>}
          <Button type="submit" variant="primary" size="lg" className="w-full" loading={m.isPending}>Send reset link</Button>
        </form>
      )}
    </AuthLayout>
  );
}

export function ResetPasswordPage() {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "";
  const [password, setPassword] = useState("");
  const m = useMutation({ mutationFn: () => api("/api/auth/reset-password", { body: { token, password } }) });
  return (
    <AuthLayout title="Choose a new password" footer={<Link to="/login" className="hover:text-ink">Back to sign in</Link>}>
      {m.isSuccess ? (
        <div className="space-y-4">
          <Callout tone="good" title="Password updated">For your security we signed you out everywhere. Sign in with your new password.</Callout>
          <Link to="/login"><Button variant="primary" className="w-full" size="lg">Sign in</Button></Link>
        </div>
      ) : (
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); m.mutate(); }}>
          {!token && <Callout tone="critical">This reset link is incomplete. Request a new one.</Callout>}
          <Field label="New password" hint="At least 10 characters.">{(id) => <Input id={id} type="password" autoComplete="new-password" required autoFocus value={password} onChange={(e) => setPassword(e.target.value)} />}</Field>
          {m.error && <Callout tone="critical">{errorMessage(m.error)}</Callout>}
          <Button type="submit" variant="primary" size="lg" className="w-full" loading={m.isPending} disabled={!token}>Update password</Button>
        </form>
      )}
    </AuthLayout>
  );
}

export function VerifyEmailPage() {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "";
  const me = useMe();
  const m = useMutation({
    mutationFn: () => api("/api/auth/verify-email", { body: { token } }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["me"] }),
  });
  useEffect(() => {
    if (token && m.isIdle) m.mutate();
  }, [token, m]);
  return (
    <AuthLayout title="Email verification">
      {m.isPending || m.isIdle ? (
        <Spinner />
      ) : m.isSuccess ? (
        <div className="space-y-4">
          <div className="flex items-center gap-2 text-[14px]"><CheckCircle2 className="size-5 text-good" aria-hidden /> Your email address is verified.</div>
          <Link to={afterAuth(me.data, null)}><Button variant="primary" className="w-full" size="lg">Continue</Button></Link>
        </div>
      ) : (
        <Callout tone="critical" title="This link is invalid or has expired">Sign in and use “Resend verification email” to get a new link.</Callout>
      )}
    </AuthLayout>
  );
}

export function InvitePage() {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "";
  const nav = useNavigate();
  const me = useMe();
  const inv = useQuery<{ organization: { name: string }; email: string; role: string }>({ queryKey: ["invite", token], queryFn: () => api(`/api/invitations/${encodeURIComponent(token)}`), enabled: !!token, retry: false });
  const accept = useMutation({
    mutationFn: () => api<{ org_id: string; role: string }>(`/api/invitations/${encodeURIComponent(token)}/accept`, { method: "POST" }),
    onSuccess: async (r) => {
      await queryClient.invalidateQueries({ queryKey: ["me"] });
      nav(`/app/${r.org_id}`);
    },
  });
  const next = `/invite?token=${encodeURIComponent(token)}`;
  return (
    <AuthLayout title="You're invited">
      {inv.isLoading || me.isLoading ? (
        <Spinner />
      ) : inv.error || !inv.data ? (
        <Callout tone="critical" title="This invitation is no longer valid">It may have expired or been revoked. Ask an admin to send a new one.</Callout>
      ) : (
        <div className="space-y-4">
          <p className="text-[14px] text-ink-2">
            Join <b className="text-ink">{inv.data.organization.name}</b> as {/^[aeiou]/.test(inv.data.role) ? "an" : "a"} <b className="text-ink">{inv.data.role}</b>.
          </p>
          {!me.data ? (
            <div className="space-y-2">
              <p className="text-[13px] text-ink-3">Sign in or create an account with <b>{inv.data.email}</b> to accept.</p>
              <Link to={`/register?email=${encodeURIComponent(inv.data.email)}&next=${encodeURIComponent(next)}`}><Button variant="primary" size="lg" className="w-full">Create account</Button></Link>
              <Link to={`/login?next=${encodeURIComponent(next)}`}><Button size="lg" className="w-full">I already have an account</Button></Link>
            </div>
          ) : me.data.user.email.toLowerCase() !== inv.data.email.toLowerCase() ? (
            <Callout tone="warning" title="Different account">This invitation is for {inv.data.email}, but you're signed in as {me.data.user.email}. Sign out and sign in with the invited address.</Callout>
          ) : (
            <>
              {accept.error && <Callout tone="critical">{errorMessage(accept.error)}</Callout>}
              <Button variant="primary" size="lg" className="w-full" loading={accept.isPending} onClick={() => accept.mutate()}>Accept invitation</Button>
            </>
          )}
        </div>
      )}
    </AuthLayout>
  );
}

export function OnboardingPage() {
  const nav = useNavigate();
  const me = useMe();
  const [name, setName] = useState("");
  const [workspace, setWorkspace] = useState("General");
  const create = useMutation({
    mutationFn: () => api<{ organization: { id: string } }>("/api/orgs", { body: { name, workspace_name: workspace || "General" } }),
    onSuccess: async (r) => {
      await queryClient.invalidateQueries({ queryKey: ["me"] });
      nav(`/app/${r.organization.id}/upload?welcome=1`);
    },
  });
  if (me.isLoading) return <Spinner />;
  if (!me.data) return <Navigate to="/login?next=/onboarding" replace />;
  return (
    <AuthLayout title="Set up your organization" subtitle="Organizations keep your team's data, dashboards and members together — fully isolated from others.">
      <ol className="mb-6 flex gap-2 text-[12px] text-ink-3" aria-label="Setup steps">
        <li className="font-medium text-ink">1. Organization</li><li aria-hidden>→</li><li>2. Upload a spreadsheet</li><li aria-hidden>→</li><li>3. Dashboard</li>
      </ol>
      <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
        <Field label="Organization name" hint="Usually your company or team name.">{(id) => <Input id={id} required autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="Acme Inc" />}</Field>
        <Field label="First workspace" hint="Workspaces group related datasets and dashboards (e.g. Sales, Finance).">{(id) => <Input id={id} value={workspace} onChange={(e) => setWorkspace(e.target.value)} />}</Field>
        {create.error && <Callout tone="critical">{errorMessage(create.error)}</Callout>}
        <Button type="submit" variant="primary" size="lg" className="w-full" loading={create.isPending}>Continue</Button>
      </form>
    </AuthLayout>
  );
}

export function AppRedirect() {
  const me = useMe();
  if (me.isLoading) return null;
  return <Navigate to={afterAuth(me.data, null)} replace />;
}
