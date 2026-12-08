import { ApiError } from "../api/errors";
import { ERROR_TEXT } from "../text";

/** 页面里显示的错误文字：服务端 message（已是中文），否则通用文案。 */
export function errorText(e: unknown): string {
  return e instanceof ApiError ? e.message : ERROR_TEXT.unknown;
}
