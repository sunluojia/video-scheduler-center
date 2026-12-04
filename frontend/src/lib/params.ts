import { useSearchParams } from "react-router";

/** 页面里的分栏写在地址栏的 tab 参数里，可以直接链到某一栏；切换分栏时清掉其他筛选。 */
export function useTab<T extends string>(tabs: readonly T[]): [T, (tab: string) => void] {
  const [params, setParams] = useSearchParams();
  const current = params.get("tab") as T;
  const tab = tabs.includes(current) ? current : tabs[0];
  return [tab, (next) => setParams({ tab: next }, { replace: true })];
}

/** 地址栏里的一个筛选值；改成空值时去掉。 */
export function useParam(name: string): [string, (value: string) => void] {
  const [params, setParams] = useSearchParams();
  return [
    params.get(name) ?? "",
    (value) =>
      setParams(
        (current) => {
          if (value) current.set(name, value);
          else current.delete(name);
          return current;
        },
        { replace: true },
      ),
  ];
}
