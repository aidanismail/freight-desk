import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ApiError, request } from "../../api/client";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { CatalogBrowser } from "./browser";

export function CatalogPage() {
  const [access, setAccess] = useState<"checking" | "locked" | "open" | "unavailable">("checking");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const lockCatalog = useCallback(() => setAccess("locked"), []);

  useEffect(() => {
    void request("/catalog/access").then(() => setAccess("open")).catch((failure: unknown) => {
      setAccess(failure instanceof ApiError && failure.status === 401 ? "locked" : "unavailable");
    });
  }, []);

  async function login(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await request("/catalog/login", { password });
      setPassword("");
      setAccess("open");
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Katalog tidak dapat dibuka.");
    } finally {
      setBusy(false);
    }
  }

  async function logout() {
    setBusy(true);
    setError("");
    try {
      await request("/catalog/logout", {});
      setAccess("locked");
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Katalog tidak dapat dikunci.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto max-w-5xl px-5 py-8">
      <header className="mb-6 flex flex-wrap items-center justify-between gap-3">
        <a href="/" className="font-semibold underline">Freight Desk</a>
        {access === "open" && <Button variant="outline" disabled={busy} onClick={() => void logout()}>Kunci katalog</Button>}
      </header>
      {access === "open" ? <CatalogBrowser onLocked={lockCatalog} /> : (
        <section className="mx-auto max-w-sm rounded-lg border border-freight-line bg-white p-5">
          <h1 className="mb-4 text-xl font-bold">Katalog internal</h1>
          {access === "locked" ? (
            <form className="grid gap-3" onSubmit={login}>
              <label htmlFor="catalog-password" className="font-medium">Password katalog</label>
              <Input id="catalog-password" type="password" autoComplete="current-password"
                maxLength={256} value={password} onChange={(event) => setPassword(event.target.value)} required />
              <Button type="submit" disabled={busy || !password}>Buka katalog</Button>
            </form>
          ) : <p role="status">{access === "checking" ? "Memuat katalog…" : "Katalog internal belum tersedia."}</p>}
        </section>
      )}
      {error && <p role="alert" className="mx-auto mt-3 max-w-sm text-freight-danger">{error}</p>}
    </main>
  );
}
