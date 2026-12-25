import type { ReactNode } from "react";
import type { ApiError } from "../api/client";
import { fmtInt } from "../lib/format";
import { usePageTitle } from "../lib/usePageTitle";
import { EmptyArt } from "../viz/icons";

export type Tone = "ok" | "warn" | "bad" | "idle" | "info";

export function Pill({ tone, children }: { tone: Tone; children: ReactNode }) {
  return <span className={`pill pill-${tone}`}>{children}</span>;
}

export function PageHeader({ title, lede, actions, docTitle }: {
  title: string;
  lede?: string;
  actions?: ReactNode;
  /** document.title override (defaults to the heading) */
  docTitle?: string;
}) {
  usePageTitle(docTitle ?? title);
  return (
    <header className="page-header">
      <div>
        <h1 tabIndex={-1}>{title}</h1>
        {lede ? <p className="lede">{lede}</p> : null}
      </div>
      {actions ? <div className="page-actions">{actions}</div> : null}
    </header>
  );
}

export function Panel({ title, aside, children, className }: {
  title?: string;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`panel ${className ?? ""}`}>
      {title ? (
        <div className="panel-head">
          <h2>{title}</h2>
          {aside}
        </div>
      ) : null}
      {children}
    </section>
  );
}

export function Stat({ label, value, hint }: { label: string; value: ReactNode; hint?: string | undefined }) {
  return (
    <div className="stat">
      <span className="stat-value">{value}</span>
      <span className="stat-label">{label}</span>
      {hint ? <span className="stat-hint">{hint}</span> : null}
    </div>
  );
}

export function Figures({ label, items }: {
  label: string;
  items: { label: string; value: number | null; hint?: string | undefined }[];
}) {
  return (
    <dl className="figures" aria-label={label}>
      {items.map((item) => (
        <div className="figure" key={item.label}>
          <dt>{item.label}</dt>
          <dd>
            {item.value === null ? (
              <span className="figure-missing">{item.hint ?? "Not retrieved"}</span>
            ) : (
              <>
                <span className="figure-value">{fmtInt(item.value)}</span>
                {item.hint ? <span className="figure-hint">{item.hint}</span> : null}
              </>
            )}
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return (
    <div className="state state-loading" role="status" aria-live="polite">
      <span className="spinner" aria-hidden="true" />
      {label}
    </div>
  );
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="state state-empty">
      <EmptyArt />
      <strong>{title}</strong>
      {children ? <div className="state-body">{children}</div> : null}
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: ApiError; onRetry?: () => void }) {
  if (error.isConnectionError)
    // The page-level banner explains how to start the backend; panels stay quiet (no alert storm).
    return (
      <div className="state state-offline" role="status">
        <strong>Backend unreachable</strong>
        <div className="state-body">This section needs the BIP API.</div>
        {onRetry ? (
          <button type="button" className="btn" onClick={onRetry}>
            Retry
          </button>
        ) : null}
      </div>
    );
  return (
    <div className="state state-error" role="alert">
      <strong>Request failed</strong>
      <div className="state-body">{error.message}</div>
      {onRetry ? (
        <button type="button" className="btn" onClick={onRetry}>
          Retry
        </button>
      ) : null}
    </div>
  );
}

export function Placeholder({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="placeholder">
      <span className="placeholder-tag">Not built yet</span>
      <strong>{title}</strong>
      <div className="state-body">{children}</div>
    </div>
  );
}

export function Mono({ children, title }: { children: ReactNode; title?: string }) {
  return (
    <code className="mono" title={title}>
      {children}
    </code>
  );
}

export function FieldError({ id, message }: { id: string; message: string | null }) {
  return message ? (
    <p className="field-error" id={id} role="alert">
      {message}
    </p>
  ) : null;
}
