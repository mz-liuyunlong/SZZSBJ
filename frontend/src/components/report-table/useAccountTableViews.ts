import { useEffect, useRef, useState } from "react";
import { backendRequest, BackendRequestError } from "@/api/backendApi";

export interface ColumnTemplate { name: string; keys: string[] }
export interface TableViews { applied: string[] | null; templates: ColumnTemplate[] }
type Mutation = { keys: string[]; name?: string } | { name: string };

export function useAccountTableViews(endpoint: string, defaults: string[], notify: (text: string) => void, owner: string | null = "") {
  const [loaded, setLoaded] = useState<{ owner: string | null; data: TableViews }>();
  const views = owner !== null && loaded?.owner === owner ? loaded.data : undefined;
  const [attempt, setAttempt] = useState(0);
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  const pending = useRef(false);

  useEffect(() => {
    if (owner === null) return;
    const controller = new AbortController();
    const { signal } = controller;
    void backendRequest<TableViews>(endpoint, { signal }).then(({ data }) => {
      if (!Array.isArray(data.templates) || !(data.applied === null || Array.isArray(data.applied))) {
        throw new Error("Invalid table views");
      }
      if (!signal.aborted) setLoaded({ owner, data });
    }).catch(() => {
      if (!signal.aborted) setFailed(true);
    });
    return () => controller.abort();
  }, [endpoint, attempt, owner]);

  const save = async (change: Mutation) => {
    if (!views || pending.current) return false;
    pending.current = true;
    setSaving(true);
    try {
      const { data } = await backendRequest<TableViews>(endpoint, {
        method: "keys" in change ? "PUT" : "DELETE",
        body: JSON.stringify(change),
      });
      setLoaded({ owner, data });
      return true;
    } catch (error) {
      notify(error instanceof BackendRequestError && error.status === 409
        ? "模板名称已存在，请换一个名称"
        : "列配置未能同步，请重试或刷新页面");
      return false;
    } finally {
      pending.current = false;
      setSaving(false);
    }
  };

  return {
    applied: views?.applied ?? defaults,
    templates: views?.templates ?? [],
    loading: !failed && !views,
    failed,
    retry: () => { setFailed(false); setAttempt((current) => current + 1); },
    saving,
    save,
  };
}

export type AccountTableViews = ReturnType<typeof useAccountTableViews>;
