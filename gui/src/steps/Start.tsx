import { useEffect, useState, type ReactNode } from "react";
import { asEngineError, openExternal } from "../engine";
import { formatBytes, useApp } from "../store";
import type { EngineError, WaApp } from "../types";
import { Button, Choice, ErrorNotice, Notice } from "../components/ui";
import type { StepId } from "../components/Shell";

const APPLE_DEVICES_URL = "https://support.apple.com/guide/devices-windows/mchl5ded2763/windows";
const ADB_URL = "https://developer.android.com/tools/releases/platform-tools";

export function resumeStep(stages: { android_decrypt: boolean; ios_backup: boolean; ios_restore: boolean }): StepId {
  if (!stages.android_decrypt) return "android";
  if (!stages.ios_backup) return "iphone";
  return "transfer";
}

export function StartStep({ onNext }: { onNext: (step: StepId) => void }) {
  const { state, run, activity, refreshState, app, appName, chooseApp } = useApp();
  const [err, setErr] = useState<EngineError | null>(null);
  const [cleaning, setCleaning] = useState(false);

  const stages = state?.stages;
  const inProgress = !!stages && (stages.android_decrypt || stages.ios_backup);
  const adbMissing = !!state && !state.adb;
  const driverMissing = !!state && !state.iphone_driver;
  // Whoever installs something that is missing comes back to this window: look again then.
  useEffect(() => {
    if (!adbMissing && !driverMissing) return;
    const again = () => void refreshState();
    window.addEventListener("focus", again);
    return () => window.removeEventListener("focus", again);
  }, [adbMissing, driverMissing, refreshState]);
  const lowDisk = !!state && state.free_bytes < 15e9;

  const [sure, setSure] = useState(false);
  const startOver = async () => {
    setErr(null);
    setCleaning(true);
    try {
      await run("clean", { confirm: "DELETE MY DATA" }, { label: "Deleting previous data" });
      await refreshState();
      setSure(false);
    } catch (e) {
      setErr(asEngineError(e));
    } finally {
      setCleaning(false);
    }
  };

  return (
    <article className="screen">
      <h1>Move your {appName} chats from Android to iPhone</h1>
      <p className="lede">
        Free, open source, and nothing leaves this computer. You will need both phones, their USB cables, and about an
        hour — most of it waiting for copies. Your chats stay on the Android phone throughout.
      </p>

      <Choice
        name="app"
        value={app}
        onChange={(v) => chooseApp(v as WaApp)}
        options={[
          { value: "regular", label: "WhatsApp", disabled: !!activity },
          {
            value: "business",
            label: "WhatsApp Business",
            detail: "Newer and less proven: ChatHaul’s developers have not yet run this transfer on real phones.",
            disabled: !!activity,
          },
        ]}
      />

      <section className="checks" aria-label="Before you begin">
        <CheckRow ok={!!state} label={state ? `Engine ${state.version} ready` : "Starting the engine"} />
        <CheckRow
          ok={!adbMissing}
          label={adbMissing ? "Android tools (adb) not found" : "Android tools ready"}
          action={
            adbMissing && (
              <Button kind="secondary" onClick={() => void openExternal(ADB_URL)}>
                Get them from Google
              </Button>
            )
          }
        />
        <CheckRow
          ok={!driverMissing}
          warn={driverMissing}
          label={driverMissing ? "Apple’s iPhone driver is missing" : "iPhone tools ready"}
          detail={driverMissing ? "Install Apple Devices, free from the Microsoft Store, and open it once. Only Apple may hand out this driver, so it cannot come with ChatHaul." : undefined}
          action={
            driverMissing && (
              <Button kind="secondary" onClick={() => void openExternal(APPLE_DEVICES_URL)}>
                Get it from Apple
              </Button>
            )
          }
        />
        <CheckRow
          ok={!lowDisk}
          warn={lowDisk}
          label={state ? `${formatBytes(state.free_bytes)} free on this computer` : "Checking disk space"}
          detail={lowDisk ? "A full iPhone backup needs roughly as much free space as the iPhone uses. You can continue; the iPhone step will tell you exactly how much." : undefined}
        />
      </section>

      {err && <ErrorNotice error={err} />}

      {inProgress && stages && (
        <Notice tone="info" title="You were partway through a migration">
          <p>
            {stages.android_decrypt && "Android chats are already decrypted"}
            {stages.ios_backup && ", the iPhone is backed up"}
            {stages.ios_restore && ", and a restore has run"}. Continue from there, or start over and delete what was
            copied.
          </p>
        </Notice>
      )}

      <div className="actions actions-sticky">
        {inProgress && stages ? (
          <>
            <Button kind="primary" onClick={() => onNext(resumeStep(stages))} disabled={!state || !!activity}>
              Continue where I left off
            </Button>
            <Button
              kind={sure ? "danger" : "quiet"}
              onClick={() => (sure ? void startOver() : setSure(true))}
              busy={cleaning}
              disabled={!!activity && !cleaning}
            >
              {sure ? "Delete it all, including the iPhone’s untouched backup" : "Start over"}
            </Button>
          </>
        ) : (
          <Button kind="primary" onClick={() => onNext("android")} disabled={!state || adbMissing || !!activity}>
            Begin
          </Button>
        )}
        <Button kind="quiet" onClick={() => onNext("repair")} disabled={!state || driverMissing || !!activity}>
          Repair message order
        </Button>
      </div>
    </article>
  );
}

function CheckRow({ ok, warn, label, detail, action }: { ok: boolean; warn?: boolean; label: string; detail?: string; action?: ReactNode }) {
  const lamp = warn ? "warn" : ok ? "ok" : "wait";
  return (
    <div className="check-row">
      <span className={`lamp lamp-${lamp}`} aria-hidden="true" />
      <div className="check-text">
        <span>{label}</span>
        {detail && <span className="check-detail">{detail}</span>}
      </div>
      {action}
    </div>
  );
}
