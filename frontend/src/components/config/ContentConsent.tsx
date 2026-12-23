/** What a person agrees to when settings may rewrite what is inside a file. */

import { useI18n } from "@/i18n/I18nContext";
import { configFieldLabel } from "@/lib/configDiff";
import { contentRewrites } from "@/lib/configGates";
import type { Config } from "@/types/api";

export function ContentConsent({ config }: { config: Config }) {
  const { t, locale } = useI18n();
  return (
    <>
      <span className="block">{t("config.contents.list")}</span>
      <span className="my-2 block font-medium text-foreground">
        {contentRewrites(config).map((field) => (
          <span key={field} className="block">
            • {configFieldLabel(field, locale)}
          </span>
        ))}
      </span>
      <span className="block">
        {t(config.copy_instead_of_move ? "config.contents.copy" : "config.contents.move")}
      </span>
    </>
  );
}
