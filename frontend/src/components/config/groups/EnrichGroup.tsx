/** Enrich — optional conversion, tagging, and repair work. */

import { useState } from "react";

import { numberInRange } from "@/components/config/constants";
import type { SectionProps } from "@/components/config/constants";
import { AiCapabilityChip, ModelTierSelect } from "@/components/config/fields/AiEngine";
import { AiTagsInput } from "@/components/config/fields/AiTagsInput";
import { CategorizeConfidenceSlider } from "@/components/config/fields/CategorizeConfidenceSlider";
import { CategorySuggestions } from "@/components/config/fields/CategorySuggestions";
import { CategoryTagsInput } from "@/components/config/fields/CategoryTagsInput";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { RuleBuilderInline } from "@/components/RuleBuilder";
import { Button } from "@/components/ui/button";
import { NumberInput } from "@/components/ui/number-input";
import { Select, SelectItem } from "@/components/ui/select";
import { Disclosure } from "@/components/ui/disclosure";
import {
  Segmented,
  SettingGroup,
  SettingRow,
  SubSetting,
  SettingSection,
} from "@/components/ui/setting-row";
import { Toggle } from "@/components/ui/toggle";
import { useAiModels } from "@/hooks/useAiModels";
import { useHardware } from "@/hooks/useHardware";
import { useI18n } from "@/i18n/I18nContext";
import { needsConsent } from "@/lib/configGates";
import { withPermission } from "@/lib/configRecipes";
import { isLocalAiOff, machineTooWeak } from "@/lib/aiTier";
import { ContentConsent } from "@/components/config/ContentConsent";
import type { Config } from "@/types/api";

export function EnrichGroup({ config, updateConfig, onReset }: SectionProps) {
  const { t } = useI18n();
  const [asking, setAsking] = useState<Partial<Config> | null>(null);
  // Switching something on that rewrites file contents asks first; switching it
  // off, or changing anything else, does not.
  const changeContents = (patch: Partial<Config>) => {
    if (needsConsent(config, { ...config, ...patch })) setAsking(patch);
    else updateConfig(withPermission(config, patch));
  };
  const { hardware, error: hardwareError, refetch: retryHardware } = useHardware();
  const { inventory } = useAiModels();

  const tooWeak = machineTooWeak(hardware);
  const localOff = hardware ? isLocalAiOff(config, hardware) : false;
  const requiredModel = inventory?.packs.find(
    (pack) => pack.pack_id === inventory.required_pack_id,
  );
  // A predecessor pack keeps local AI working until the current one is installed.
  const modelReady = inventory?.active_pack_id != null || requiredModel?.state === "ready";
  const modelMissing = !localOff && !modelReady;

  const categorizeBlocked = config.preserve_subfolders || localOff || modelMissing;
  const categorizeReason = config.preserve_subfolders
    ? t("config.folder.disablePreserve")
    : localOff
      ? tooWeak
        ? t("config.folder.machineWeak")
        : t("config.folder.enableLocal")
      : modelMissing
        ? t("config.folder.installLocal")
        : undefined;

  const labels = config.ai_tagging_labels;
  const lossyFormat = config.image_format === "jpeg" || config.image_format === "webp";

  return (
    <SettingGroup
      id="group-enrich"
      title={t("config.group.enrich.label")}
      subtitle={t("config.group.enrich.description")}
      onReset={onReset}
      resetLabel={t("config.rail.resetGroup")}
    >
      <ConfirmDialog
        open={asking !== null}
        title={t("config.contents.title")}
        description={asking && <ContentConsent config={{ ...config, ...asking }} />}
        confirmLabel={t("config.contents.confirm")}
        variant="default"
        onClose={() => setAsking(null)}
        onConfirm={() => {
          if (asking) updateConfig(withPermission(config, asking));
          setAsking(null);
        }}
      />
      <SettingSection title={t("config.rail.conversion")} />
      <SettingRow
        id="setting-conversion"
        field={["convert_images", "image_format"]}
        label={t("config.conversion.images")}
        description={t("config.conversion.imagesHelp")}
        htmlFor="convert-images"
        sub={
          config.convert_images && lossyFormat ? (
            <SubSetting
              field="image_quality"
              label={t("config.conversion.quality")}
              htmlFor="image-quality"
            >
              <input
                id="image-quality"
                type="range"
                min={60}
                max={100}
                value={config.image_quality}
                onChange={(event) => updateConfig({ image_quality: Number(event.target.value) })}
                className="w-32"
              />
              <span className="w-7 text-right font-mono text-xs text-foreground">
                {config.image_quality}
              </span>
            </SubSetting>
          ) : undefined
        }
      >
        <Toggle
          id="convert-images"
          label={t("config.conversion.images")}
          checked={config.convert_images}
          onChange={(value) => changeContents({ convert_images: value })}
        />
        <Select
          aria-label={t("config.conversion.imageFormat")}
          value={config.image_format}
          disabled={!config.convert_images}
          onValueChange={(value) => updateConfig({ image_format: value as Config["image_format"] })}
          className="w-28"
        >
          <SelectItem value="jpeg">JPEG</SelectItem>
          <SelectItem value="png">PNG</SelectItem>
          <SelectItem value="webp">WebP</SelectItem>
          <SelectItem value="tiff">TIFF</SelectItem>
        </Select>
      </SettingRow>

      <SettingRow
        field={["convert_videos", "video_format"]}
        label={t("config.conversion.videos")}
        description={t("config.conversion.videosHelp")}
        htmlFor="convert-videos"
        sub={
          config.convert_videos ? (
            <SubSetting field="video_quality" label={t("config.conversion.videoQuality")}>
              <Segmented
                name="video-quality"
                label={t("config.conversion.videoQuality")}
                value={config.video_quality}
                options={[
                  { value: "low", label: t("config.quality.low") },
                  { value: "medium", label: t("config.quality.medium") },
                  { value: "high", label: t("config.quality.high") },
                ]}
                onChange={(value) => updateConfig({ video_quality: value })}
              />
            </SubSetting>
          ) : undefined
        }
      >
        <Toggle
          id="convert-videos"
          label={t("config.conversion.videos")}
          checked={config.convert_videos}
          onChange={(value) => changeContents({ convert_videos: value })}
        />
        <Select
          aria-label={t("config.conversion.videoFormat")}
          value={config.video_format}
          disabled={!config.convert_videos}
          onValueChange={(value) => updateConfig({ video_format: value as Config["video_format"] })}
          className="w-28"
        >
          <SelectItem value="mp4">MP4</SelectItem>
          <SelectItem value="mkv">MKV</SelectItem>
          <SelectItem value="mov">MOV</SelectItem>
          <SelectItem value="webm">WebM</SelectItem>
          <SelectItem value="avi">AVI</SelectItem>
        </Select>
      </SettingRow>

      <SettingSection title={t("config.rail.ai")} />
      <div
        id="setting-ai"
        data-local-ai-setup
        tabIndex={-1}
        role="group"
        aria-label={t("config.rail.ai")}
        className="scroll-mt-[5.5rem] space-y-3 border-b border-border p-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
      >
        {hardware ? (
          <>
            <AiCapabilityChip hardware={hardware} config={config} />
            <ModelTierSelect hardware={hardware} config={config} updateConfig={updateConfig} />
          </>
        ) : hardwareError ? (
          <div role="alert" className="space-y-2 text-xs text-error">
            <p>{t("config.ai.hardwareUnavailable")}</p>
            <Button variant="outline" size="sm" onClick={() => void retryHardware()}>
              {t("state.retry")}
            </Button>
          </div>
        ) : (
          <p role="status" className="text-xs text-muted-foreground">
            {t("config.ai.hardwareChecking")}
          </p>
        )}
      </div>

      <SettingRow
        field="ai_tagging_enabled"
        label={t("config.ai.enabled")}
        description={t("config.ai.explanation")}
        htmlFor="ai-enabled"
        badge={
          // Tagging runs on this machine and nowhere else, so the badge is
          // unconditional rather than a property of a chosen provider.
          <span className="rounded-full bg-tint-success px-2 py-0.5 text-3xs font-semibold text-success">
            {t("config.ai.offlineBadge")}
          </span>
        }
      >
        <Toggle
          id="ai-enabled"
          label={t("config.ai.enabled")}
          checked={config.ai_tagging_enabled}
          onChange={(value) => changeContents({ ai_tagging_enabled: value })}
        />
      </SettingRow>

      {config.ai_tagging_enabled && (
        <>
          <SettingRow
            field={["embed_tags_in_files", "preservation_profile"]}
            label={t("config.ai.embed")}
            description={t("config.ai.embedHelp")}
            htmlFor="ai-embed"
          >
            <Select
              id="ai-embed"
              value={
                config.embed_tags_in_files
                  ? "embedded"
                  : config.preservation_profile.derived_metadata === "sidecar_and_report"
                    ? "sidecar"
                    : "report"
              }
              onValueChange={(value) =>
                changeContents({
                  embed_tags_in_files: value === "embedded",
                  preservation_profile: {
                    ...config.preservation_profile,
                    derived_metadata: value === "sidecar" ? "sidecar_and_report" : "report_only",
                  },
                })
              }
              className="w-48"
            >
              <SelectItem value="report">{t("config.ai.writeReport")}</SelectItem>
              <SelectItem value="sidecar">{t("config.ai.writeSidecar")}</SelectItem>
              <SelectItem value="embedded">{t("config.ai.writeEmbedded")}</SelectItem>
            </Select>
          </SettingRow>

          <SettingRow
            field="ai_location_tags_enabled"
            label={t("config.ai.location")}
            description={t("config.ai.locationHelp")}
            htmlFor="ai-location"
          >
            <Toggle
              id="ai-location"
              label={t("config.ai.location")}
              checked={config.ai_location_tags_enabled}
              onChange={(value) => updateConfig({ ai_location_tags_enabled: value })}
            />
          </SettingRow>

          <Disclosure summary={t("config.ai.advanced")}>
            {!localOff && (
              <SettingRow
                field={["ai_tagging_labels", "ai_tagging_labels_provenance"]}
                label={t("config.ai.labels")}
                description={t("config.ai.labelsHelp")}
                stacked
                last
              >
                <AiTagsInput
                  labels={labels}
                  onCommit={(next) =>
                    updateConfig({
                      ai_tagging_labels: next,
                      ai_tagging_labels_provenance: "custom",
                    })
                  }
                />
                {config.ai_tagging_labels_provenance === "custom" && (
                  <button
                    type="button"
                    onClick={() => updateConfig({ ai_tagging_labels_provenance: "bundled" })}
                    className="mt-2 text-xs text-primary underline underline-offset-2"
                  >
                    {t("config.vocabulary.restore")}
                  </button>
                )}
              </SettingRow>
            )}

            <div className="grid gap-4 sm:grid-cols-2">
              <SettingRow
                field="ai_tagging_max_tags"
                label={t("config.ai.maxTags")}
                htmlFor="ai-max-tags"
                stacked
                last
              >
                <NumberInput
                  id="ai-max-tags"
                  min={1}
                  max={50}
                  value={config.ai_tagging_max_tags}
                  parse={numberInRange(1, 50, true)}
                  onCommit={(value) => updateConfig({ ai_tagging_max_tags: value })}
                />
              </SettingRow>
              <SettingRow
                field="ai_tagging_confidence_threshold"
                label={t("config.ai.confidence")}
                htmlFor="ai-confidence"
                stacked
                last
              >
                <NumberInput
                  id="ai-confidence"
                  min={0}
                  max={1}
                  step={0.05}
                  value={config.ai_tagging_confidence_threshold}
                  parse={numberInRange(0, 1)}
                  onCommit={(value) => updateConfig({ ai_tagging_confidence_threshold: value })}
                />
              </SettingRow>
            </div>
          </Disclosure>
        </>
      )}

      <SettingRow
        field="categorize_enabled"
        label={t("config.folder.categorize")}
        description={t("config.folder.categorizeHelp")}
        htmlFor="categorize-enabled"
        disabled={categorizeBlocked}
        disabledReason={categorizeReason}
      >
        <Toggle
          id="categorize-enabled"
          label={t("config.folder.categorize")}
          checked={config.categorize_enabled}
          disabled={categorizeBlocked}
          onChange={(value) => updateConfig({ categorize_enabled: value })}
        />
      </SettingRow>

      {config.categorize_enabled && !categorizeBlocked && (
        <Disclosure summary={t("config.folder.advanced")}>
          <SettingRow
            field={["categorize_categories", "categorize_categories_provenance"]}
            label={t("config.folder.categories")}
            description={t("config.folder.categoriesHelp")}
            stacked
            last
          >
            <CategoryTagsInput
              categories={config.categorize_categories}
              onChange={(next) =>
                updateConfig({
                  categorize_categories: next,
                  categorize_categories_provenance: "custom",
                })
              }
            />
            {config.categorize_categories_provenance === "custom" && (
              <button
                type="button"
                onClick={() => updateConfig({ categorize_categories_provenance: "bundled" })}
                className="mt-2 text-xs text-primary underline underline-offset-2"
              >
                {t("config.vocabulary.restore")}
              </button>
            )}
            <CategorySuggestions
              categories={config.categorize_categories}
              hasSource={Boolean(config.source_directory)}
              onAdd={(category) =>
                updateConfig({
                  categorize_categories: [...config.categorize_categories, category],
                  categorize_categories_provenance: "custom",
                })
              }
            />
          </SettingRow>
          <SettingRow
            field="categorize_confidence_threshold"
            label={t("config.folder.confident")}
            stacked
            last
          >
            <CategorizeConfidenceSlider
              value={config.categorize_confidence_threshold}
              onChange={(value) => updateConfig({ categorize_confidence_threshold: value })}
            />
          </SettingRow>
          <SettingRow
            field="categorize_min_margin"
            label={t("config.folder.margin")}
            htmlFor="categorize-margin"
            stacked
            last
          >
            <NumberInput
              id="categorize-margin"
              min={0}
              max={0.5}
              step={0.05}
              value={config.categorize_min_margin}
              parse={numberInRange(0, 0.5)}
              onCommit={(value) => updateConfig({ categorize_min_margin: value })}
              className="max-w-[8rem]"
            />
          </SettingRow>
        </Disclosure>
      )}

      <SettingSection title={t("config.rail.rules")} />
      <SettingRow
        id="setting-rules"
        field={["rules_enabled", "rule_set"]}
        label={t("rules.enable")}
        description={t("config.rules.help")}
        htmlFor="rules-enabled"
      >
        <Toggle
          id="rules-enabled"
          label={t("rules.enable")}
          checked={config.rules_enabled}
          onChange={(value) => updateConfig({ rules_enabled: value })}
        />
      </SettingRow>

      {config.rules_enabled && (
        <Disclosure summary={t("config.rules.edit")}>
          <RuleBuilderInline config={config} updateConfig={updateConfig} />
        </Disclosure>
      )}

      <SettingSection title={t("config.rail.maintenance")} />
      <SettingRow
        id="setting-maintenance"
        field="override_metadata"
        label={t("config.other.fixDates")}
        description={t("config.other.fixDatesHelp")}
        htmlFor="override-metadata"
      >
        <Toggle
          id="override-metadata"
          label={t("config.other.fixDates")}
          checked={config.override_metadata}
          onChange={(value) => changeContents({ override_metadata: value })}
        />
      </SettingRow>

      <SettingRow
        field="repair_enabled"
        label={t("config.other.repair")}
        description={t("config.other.repairHelp")}
        htmlFor="repair-enabled"
      >
        <Toggle
          id="repair-enabled"
          label={t("config.other.repair")}
          checked={config.repair_enabled}
          onChange={(value) => changeContents({ repair_enabled: value })}
        />
      </SettingRow>

      <SettingRow
        field="index_workers"
        label={t("config.indexWorkers.label")}
        description={t("config.indexWorkers.help")}
        htmlFor="index-workers"
      >
        <div className="flex items-center gap-2">
          <NumberInput
            id="index-workers"
            min={0}
            max={32}
            // 0 and empty both mean "ask the machine", which is what the
            // placeholder says. Storing null rather than a number is what keeps
            // the setting automatic on a machine with a different core count.
            value={config.index_workers}
            placeholder={t("config.indexWorkers.auto")}
            parse={numberInRange(0, 32, true)}
            onCommit={(value) => updateConfig({ index_workers: value === 0 ? null : value })}
            onClear={() => updateConfig({ index_workers: null })}
            className="w-28"
          />
          {config.index_workers === null && (
            <span className="text-xs text-faint">{t("config.indexWorkers.auto")}</span>
          )}
        </div>
      </SettingRow>

      <SettingRow
        field="thumbnail_cache_enabled"
        label={t("config.thumbnailCache.label")}
        description={t("config.thumbnailCache.help")}
        htmlFor="thumbnail-cache-enabled"
        last
        sub={
          config.thumbnail_cache_enabled ? (
            <SubSetting
              field="thumbnail_cache_budget_bytes"
              label={t("config.thumbnailCache.budget")}
              description={t("config.thumbnailCache.budgetHelp")}
              htmlFor="thumbnail-cache-budget"
            >
              <NumberInput
                id="thumbnail-cache-budget"
                min={16}
                max={16384}
                step={16}
                value={Math.round(config.thumbnail_cache_budget_bytes / (1024 * 1024))}
                parse={numberInRange(16, 16384, true)}
                onCommit={(value) =>
                  updateConfig({ thumbnail_cache_budget_bytes: value * 1024 * 1024 })
                }
                className="w-28"
              />
              <span className="text-xs text-faint">{t("config.unit.mb")}</span>
            </SubSetting>
          ) : undefined
        }
      >
        <Toggle
          id="thumbnail-cache-enabled"
          label={t("config.thumbnailCache.label")}
          checked={config.thumbnail_cache_enabled}
          onChange={(value) => updateConfig({ thumbnail_cache_enabled: value })}
        />
      </SettingRow>
    </SettingGroup>
  );
}
