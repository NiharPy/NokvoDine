"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react";

import { ApiError, getOrders, type Order } from "@/lib/api";

/**
 * The order board, kept current, with a note of what has just arrived.
 *
 * ⚠️ THE BOARD DID NOT REFRESH AT ALL BEFORE THIS. `orders/page.tsx` loaded
 * once on mount and never again, so an order placed while somebody was looking
 * straight at the screen did not appear until they reloaded the page. A kitchen
 * cannot be expected to press F5 on a hunch, and an alarm bolted onto a board
 * that never changes would announce nothing.
 *
 * ⚠️ IT LIVES IN THE CONSOLE LAYOUT, NOT ON THE ORDERS PAGE, because an order
 * arriving while the owner is editing the menu is exactly the one that gets
 * missed. Polling once for the whole console is also why this is a context
 * rather than a hook called in two places — two pollers would double the load
 * and could disagree about what is new.
 */

/** How often the board re-reads. A kitchen tablet on wifi can afford five
 *  seconds; a minute is long enough for a diner to wonder if anyone is there. */
const POLL_MS = 5_000;

type LiveOrders = {
  orders: Order[] | null;
  error: string | null;
  /** Orders that appeared since the last acknowledgement, newest first. */
  arrived: Order[];
  acknowledge: () => void;
  refresh: () => Promise<void>;
  /** For the board's own optimistic updates when an operator advances one. */
  replace: (order: Order) => void;
};

const Context = createContext<LiveOrders | null>(null);

export function useLiveOrders(): LiveOrders {
  const found = useContext(Context);
  if (!found) throw new Error("useLiveOrders must be used inside the console layout");
  return found;
}

export function LiveOrdersProvider({ children }: { children: React.ReactNode }) {
  const [orders, setOrders] = useState<Order[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [arrived, setArrived] = useState<Order[]>([]);

  // ⚠️ SEEDED ON THE FIRST READ, NOT EMPTY. Without this every order already on
  // the board sounds the alarm the moment the console is opened — which is the
  // one time a kitchen is definitely already looking at it, and the fastest way
  // to teach somebody to ignore the sound.
  const seen = useRef<Set<number> | null>(null);

  const apply = useCallback((data: Order[]) => {
    if (seen.current === null) {
      seen.current = new Set(data.map((o) => o.id));
      setOrders(data);
      return;
    }

    // Only `new` counts as an arrival. An order moving to `preparing` because
    // somebody in the kitchen pressed a button is not news to them.
    const fresh = data.filter(
      (o) => o.status === "new" && !seen.current!.has(o.id),
    );
    for (const order of data) seen.current.add(order.id);

    setOrders(data);
    if (fresh.length) {
      setArrived((prev) => [...fresh, ...prev]);
    }
  }, []);

  const refresh = useCallback(async () => {
    try {
      const data = await getOrders();
      apply(data);
      setError(null);
    } catch (err) {
      // ⚠️ THE BOARD IS NOT CLEARED ON A FAILED POLL. A kitchen staring at an
      // empty screen because the wifi blinked is worse than one looking at
      // orders a few seconds stale.
      setError(err instanceof ApiError ? err.message : "Could not load orders.");
    }
  }, [apply]);

  useEffect(() => {
    let alive = true;
    const tick = () => {
      if (!alive) return;
      void refresh();
    };
    tick();
    const timer = setInterval(tick, POLL_MS);

    // Coming back to the tab should not wait out the interval — the operator
    // has just looked, and the first thing they should see is the truth.
    const onVisible = () => {
      if (document.visibilityState === "visible") tick();
    };
    document.addEventListener("visibilitychange", onVisible);

    return () => {
      alive = false;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [refresh]);

  const acknowledge = useCallback(() => setArrived([]), []);

  const replace = useCallback((order: Order) => {
    setOrders((prev) => (prev ?? []).map((o) => (o.id === order.id ? order : o)));
    // Advancing an order is an acknowledgement of it.
    setArrived((prev) => prev.filter((o) => o.id !== order.id));
  }, []);

  return (
    <Context.Provider
      value={{ orders, error, arrived, acknowledge, refresh, replace }}
    >
      {children}
    </Context.Provider>
  );
}
