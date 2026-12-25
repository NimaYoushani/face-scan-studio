import { type ButtonHTMLAttributes, type ReactNode, useEffect, useRef, useState } from "react";
import type { UnitTone } from "../services/format";
import type { Tone } from "../services/labels";

export const cx = (...parts: (string | false | null | undefined)[]): string => parts.filter(Boolean).join(" ");
const clamp01 = (v: number): number => (Number.isFinite(v) ? Math.min(1, Math.max(0, v)) : 0);

/** Status chip. `dot` adds the round indicator (blinking for the live tone, unless reduced motion is requested). */
export function Chip({ tone = "neutral", dot, title, children }: { tone?: Tone; dot?: boolean; title?: string; children: ReactNode }) {
  return (
    <span className={cx("chip", `chip-${tone}`)} title={title}>
      {dot && <span className="chip-dot" aria-hidden="true" />}
      {children}
    </span>
  );
}

/** The unit tag tells the truth: mm (estimated / validated), ratio, relative to face width, or unavailable. */
export function UnitTag({ tone, children }: { tone: UnitTone; children: ReactNode }) {
  return <span className={cx("unit", `unit-${tone}`)}>{children}</span>;
}

/** The product mark: two viewfinder corners on a dark lens plate. Decorative. */
export function Mark({ size = 32 }: { size?: number }) {
  const c = Math.round(size * 0.4), o = Math.round(size * 0.14);
  return (
    <span className="relative inline-block flex-none bg-lens" style={{ width: size, height: size }} aria-hidden="true">
      <span className="vf-corner vf-tl" style={{ width: c, height: c, top: o, left: o }} />
      <span className="vf-corner vf-br" style={{ width: c, height: c, bottom: o, right: o }} />
    </span>
  );
}

/** Numbers and technical strings are always laid out left-to-right inside the right-to-left page. */
export function Num({ children }: { children: ReactNode }) {
  return <bdi className="num">{children}</bdi>;
}

type Variant = "default" | "primary" | "danger" | "solid-danger" | "ghost";
export function Button({ variant = "default", size, busy, className, children, disabled, type = "button", ...rest }:
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: "sm" | "lg"; busy?: boolean }) {
  return (
    <button
      type={type}
      className={cx("btn", variant !== "default" && `btn-${variant}`, size && `btn-${size}`, className)}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      {...rest}
    >
      {busy ? "…" : null}
      {children}
    </button>
  );
}

export function Notice({ tone = "info", title, children }: { tone?: "info" | "warn" | "bad" | "ok"; title?: string; children?: ReactNode }) {
  return (
    <div className={cx("notice", `notice-${tone}`)} role={tone === "bad" ? "alert" : "status"}>
      <div className="min-w-0">
        {title && <div className="font-extrabold">{title}</div>}
        {children && <div>{children}</div>}
      </div>
    </div>
  );
}

/** Ruler scale: a progress / quality bar drawn as a measuring scale. */
export function Ruler({ value, tone, dark, label }: { value: number | null; tone?: "ok" | "warn" | "bad"; dark?: boolean; label: string }) {
  const pct = value === null ? 0 : Math.round(clamp01(value) * 100);
  return (
    <div className={cx("ruler", tone && `ruler-${tone}`, dark && "ruler-dark")} role="progressbar" aria-label={label}
      aria-valuemin={0} aria-valuemax={100} aria-valuenow={value === null ? undefined : pct}>
      <i style={{ inlineSize: `${pct}%` }} />
    </div>
  );
}

/** Datasheet band: a heavy rule, the title in the gutter on the start side, the content beside it. */
export function Band({ title, hint, id, children }: { title: string; hint?: ReactNode; id?: string; children: ReactNode }) {
  return (
    <section className="band" aria-labelledby={id ? `${id}-title` : undefined} id={id}>
      <header>
        <h2 className="band-title" id={id ? `${id}-title` : undefined}>{title}</h2>
        {hint && <p className="band-hint">{hint}</p>}
      </header>
      <div className="min-w-0">{children}</div>
    </section>
  );
}

export function Plate({ title, actions, children, className }: { title?: string; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={cx("plate", className)}>
      {(title || actions) && (
        <header className="mb-3 flex flex-wrap items-center justify-between gap-2">
          {title && <h2 className="text-lg">{title}</h2>}
          {actions}
        </header>
      )}
      {children}
    </section>
  );
}

export function Busy({ children = "در حال بارگذاری…" }: { children?: ReactNode }) {
  return <p className="py-6 text-center text-ink-2" role="status" aria-live="polite">{children}</p>;
}

export function CopyButton({ text, label = "کپی" }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);
  const onClick = async () => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = document.createElement("textarea");           // clipboard API is unavailable on plain http / old browsers
      ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); } catch { /* nothing more to try */ }
      ta.remove();
    }
    setDone(true);
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setDone(false), 1800);
  };
  return <Button size="sm" onClick={onClick} aria-live="polite">{done ? "کپی شد" : label}</Button>;
}

/** Direction arrow. Drawn with SVG so right-to-left layout can never flip it. */
export function Arrow({ dir, size = 56 }: { dir: "left" | "right" | "up" | "down"; size?: number }) {
  const rotate = { right: 0, down: 90, left: 180, up: 270 }[dir];
  return (
    <svg width={size} height={size} viewBox="0 0 48 48" aria-hidden="true" style={{ transform: `rotate(${rotate}deg)` }}>
      <path d="M6 24h32M26 10l14 14-14 14" fill="none" stroke="currentColor" strokeWidth="5" strokeLinecap="square" strokeLinejoin="miter" />
    </svg>
  );
}

export function KeyValue({ items }: { items: { k: string; v: ReactNode }[] }) {
  return (
    <dl className="kv">
      {items.map((it) => (
        <div key={it.k} className="contents">
          <dt>{it.k}</dt>
          <dd>{it.v}</dd>
        </div>
      ))}
    </dl>
  );
}
