import { useSyncExternalStore } from "react";

/** 危险操作前先问一句：confirm({...}) 返回用户是否确认，对话框由外壳里的 ConfirmHost 显示。 */

type ConfirmRequest = {
  title: string;
  description?: string;
  action?: string;
  destructive?: boolean;
  resolve: (ok: boolean) => void;
};

let current: ConfirmRequest | undefined;
const listeners = new Set<() => void>();

function show(request: ConfirmRequest | undefined) {
  current = request;
  for (const listener of listeners) listener();
}

export function confirm(options: Omit<ConfirmRequest, "resolve">): Promise<boolean> {
  current?.resolve(false);
  return new Promise((resolve) => show({ ...options, resolve }));
}

export function answer(ok: boolean) {
  current?.resolve(ok);
  show(undefined);
}

export function useConfirmRequest(): ConfirmRequest | undefined {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => current,
  );
}
