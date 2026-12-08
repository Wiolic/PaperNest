// 占位，第 4 段合入时替换（签名保持不变）。
import { useQuery } from "@tanstack/react-query";
import { client, unwrap } from "../api/client";
import { qk } from "../api/queries";
import { SETTINGS_TEXT } from "../text";

export function ExtensionCard({ variant }: { variant: "full" | "compact" }) {
  const status = useQuery({
    queryKey: [...qk.acquire, "status"],
    queryFn: () => unwrap(client.GET("/api/v1/acquire/status")),
  });
  return (
    <div className="card" data-variant={variant}>
      {status.isSuccess
        ? status.data.extension_paired
          ? SETTINGS_TEXT.extPaired
          : SETTINGS_TEXT.extUnpaired
        : "…"}
    </div>
  );
}
