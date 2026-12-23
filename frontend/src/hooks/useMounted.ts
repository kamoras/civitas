import { useSyncExternalStore } from "react";

const noopSubscribe = () => () => {};

/** True after hydration, false during SSR and the first client render: the
 * useSyncExternalStore server/client-snapshot idiom, which avoids a
 * setState-in-effect. */
export function useMounted(): boolean {
  return useSyncExternalStore(
    noopSubscribe,
    () => true,
    () => false
  );
}
