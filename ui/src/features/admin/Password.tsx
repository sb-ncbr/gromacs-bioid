/**
 * The admin password (POST /admin/password). A change ends every session,
 * this one included; the answer is a new session, so the page stays signed in.
 */
import { useState, type FormEvent } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import { Button, Input } from "@e-infra/design-system";
import { KeyRound } from "lucide-react";
import { apiErrorMessage } from "../../lib/api/client";
import { adminApi, isUnauthorized } from "../../lib/api/admin";
import { useAdmin } from "./session";
import { Section } from "./ui";

export function PasswordSection() {
  const { token, signOut, renew } = useAdmin();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [repeat, setRepeat] = useState("");
  const info = useQuery({
    queryKey: ["admin", "password", token],
    queryFn: () => adminApi.passwordInfo(token),
    retry: false,
  });
  const minLength = info.data?.min_length ?? 12;
  const change = useMutation({
    mutationFn: () => adminApi.changePassword(token, current, next),
    onSuccess: (session) => {
      setCurrent("");
      setNext("");
      setRepeat("");
      toast.success("Password changed; other sessions are signed out");
      renew(session);
    },
    onError: (err) => {
      if (isUnauthorized(err)) signOut(apiErrorMessage(err, "Sign in to the admin page."));
    },
  });
  const mismatch = repeat !== "" && repeat !== next;
  const ready = current !== "" && next.length >= minLength && next === repeat && !change.isPending;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (ready) change.mutate();
  };
  const error = change.isError && !isUnauthorized(change.error)
    ? apiErrorMessage(change.error, "Could not change the password.")
    : mismatch
      ? "The new passwords differ."
      : null;

  return (
    <Section id="password" title="Admin password" icon={KeyRound}>
      <form onSubmit={submit} className="flex flex-col gap-3" aria-describedby="admin-password-note">
        <p id="admin-password-note" className="text-xs text-text-muted">
          {info.data?.source === "page"
            ? "Set on this page."
            : "From the server configuration (BAT3_ADMIN_PASSWORD)."}{" "}
          A change signs out every other session.
        </p>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <label className="flex flex-col gap-1 text-xs text-text-muted">
            Current password
            <Input
              type="password"
              autoComplete="current-password"
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-text-muted">
            New password
            <Input
              type="password"
              autoComplete="new-password"
              minLength={minLength}
              maxLength={256}
              value={next}
              onChange={(e) => setNext(e.target.value)}
            />
            <span>at least {minLength} characters</span>
          </label>
          <label className="flex flex-col gap-1 text-xs text-text-muted">
            New password again
            <Input
              type="password"
              autoComplete="new-password"
              value={repeat}
              onChange={(e) => setRepeat(e.target.value)}
              aria-invalid={mismatch}
            />
          </label>
        </div>
        {error && (
          <p role="alert" className="text-sm text-(--vm-error)">
            {error}
          </p>
        )}
        <div>
          <Button type="submit" size="sm" disabled={!ready}>
            {change.isPending ? "Changing…" : "Change password"}
          </Button>
        </div>
      </form>
    </Section>
  );
}
