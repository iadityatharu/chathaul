import { useEffect, useState } from "react";
import { asEngineError } from "../engine";
import { formatCount, useApp } from "../store";
import type { EngineError, RepairResult } from "../types";
import { Berth, Button, Check, ErrorNotice, Notice, ProgressBar, Steps } from "../components/ui";

// The engine refuses the restore without the exact phrase, so the person types it here.
const RESTORE_PHRASE = "RESTORE MY IPHONE";

type Phase = "prepare" | "checking" | "confirm" | "restoring" | "nothing" | "done";

/** Puts the messages of an earlier transfer back in order: fresh backup, repair, restore. No Android phone needed. */
export function RepairStep({ onExit }: { onExit: () => void }) {
  const { devices, setPolling, run, activity, app, appName, state } = useApp();
  const waiting = state?.repair ?? null;
  const [phase, setPhase] = useState<Phase>("prepare");
  const [findMyOff, setFindMyOff] = useState(false);
  const [typed, setTyped] = useState("");
  const [result, setResult] = useState<RepairResult>({ chats: 0, labels: 0, labelled: 0 });
  const [restarted, setRestarted] = useState(false);
  const [err, setErr] = useState<EngineError | null>(null);

  useEffect(() => {
    setPolling(true);
    return () => setPolling(false);
  }, [setPolling]);

  const phone = devices?.iphone ?? null;
  const encrypted = !!phone?.will_encrypt;
  const ready = !!phone && !encrypted;

  const check = async () => {
    setErr(null);
    setTyped("");
    setPhase("checking");
    try {
      await run("ios.backup", {}, { label: "Backing up the iPhone", stages: ["ios_backup"] });
      const r = await run<RepairResult>("repair", {}, { label: "Putting the messages in order" });
      setResult(r);
      setPhase(r.chats || r.labels || r.labelled ? "confirm" : "nothing");
    } catch (e) {
      setErr(asEngineError(e));
      setPhase("prepare");
    }
  };

  const resume = () => {
    if (!waiting) return;
    setErr(null);
    setTyped("");
    setResult(waiting);
    setPhase("confirm");
  };

  // After a failed restore the iPhone can hang on "Restore in Progress" and refuse the next one until it restarts.
  const restart = async () => {
    try {
      await run("ios.restart", {}, { label: "Restarting the iPhone" });
      setErr(null);
      setRestarted(true);
    } catch (e) {
      setErr(asEngineError(e));
    }
  };

  const restore = async () => {
    setErr(null);
    setRestarted(false);
    setPhase("restoring");
    try {
      if (app !== "business") await run("inject", {}, { label: "Adding the repaired chats to the backup", stages: ["inject"] });
      await run("ios.restore", { confirm: typed.trim() }, { label: "Restoring to the iPhone", stages: ["ios_restore"] });
      setPhase("done");
    } catch (e) {
      const error = asEngineError(e);
      setErr(error);
      setPhase(error.code === "backup_too_old" ? "prepare" : "confirm");
    }
  };

  return (
    <article className="screen">
      <h1>Repair message order</h1>

      {phase === "prepare" && (
        <>
          <p className="lede">
            For {appName} chats you already moved with ChatHaul, when new messages show up among the old ones. It backs up the iPhone, puts every chat in order by date, and restores {appName}. Messages you received since then stay{app === "business" ? ", and labels from the Android phone are added" : ""}. The Android phone does not need to be connected.
          </p>
          <Berth
            kind="iphone"
            lamp={!devices || !phone ? "wait" : encrypted ? "warn" : "ok"}
            title={phone ? phone.name || "iPhone" : "Waiting for the iPhone"}
            detail={phone ? `iOS ${phone.ios_version}${encrypted ? ", encrypted backups on" : ", ready"}` : devices?.iphone_error ?? "plug it in, unlock it, and tap Trust if asked"}
          />
          {encrypted && (
            <Notice tone="warn" title="Turn off backup encryption first">
              <p>In Finder (on Windows: Apple Devices), select the iPhone and untick “Encrypt local backup”. This screen notices by itself.</p>
            </Notice>
          )}
          {err && <ErrorNotice error={err} />}
          {waiting && (
            <Notice tone="ok" title="A finished repair is waiting on this computer">
              <p>It is not on the iPhone yet. You can continue with it without a new backup. Messages that arrived after{waiting.taken ? ` ${new Date(waiting.taken * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}` : " that backup"} are not in it.</p>
              <Button kind="secondary" onClick={resume} disabled={!ready || !findMyOff || !!activity}>
                Continue with it
              </Button>
            </Notice>
          )}
          <Notice tone="warn" title="Before you start">
            <Steps
              items={[
                <>
                  Turn off <b>Find My iPhone</b>: Settings › your name › Find My. Greyed out? Turn off <b>Stolen Device Protection</b> first (Settings › Face ID &amp; Passcode); it can make you wait an hour.
                </>,
                <>Pick a quiet time, often one to two hours. {appName} messages that arrive after the backup starts can be lost.</>,
                <>Keep the iPhone plugged in and this computer awake.</>,
              ]}
            />
          </Notice>
          <Check checked={findMyOff} onChange={setFindMyOff} label="Find My iPhone is off" detail="Tick this once you have switched it off on the iPhone." />
          <div className="actions actions-sticky">
            <Button kind="primary" onClick={() => void check()} disabled={!ready || !findMyOff || !!activity}>
              Back up and check the order
            </Button>
            <Button kind="quiet" onClick={onExit} disabled={!!activity}>
              Back to Start
            </Button>
          </div>
        </>
      )}

      {(phase === "checking" || phase === "restoring") && activity && (
        <>
          <ProgressBar pct={activity.pct} label={phase === "restoring" ? `${activity.label} — do not unplug the iPhone` : activity.label} />
          <p className="aside">
            {phase === "restoring"
              ? "The iPhone restarts by itself. Leave it plugged in until this screen says it is finished."
              : "If the iPhone asks for its passcode, enter it. The backup often takes 15–40 minutes. Nothing on the iPhone changes yet."}
          </p>
        </>
      )}

      {phase === "confirm" && (
        <>
          <Notice tone="ok" title={result.chats ? `${formatCount(result.chats)} ${result.chats === 1 ? "chat is" : "chats are"} back in order on this computer` : "The labels are ready on this computer"}>
            {(result.labels > 0 || result.labelled > 0) && (
              <p>
                Labels from the Android phone: {formatCount(result.labels)} added, put on chats {formatCount(result.labelled)} times. The labels already on the iPhone stay.
              </p>
            )}
            <p>No message was added, changed or removed. The last part puts this on the iPhone. It sends {appName} only; other apps should stay as they are.</p>
          </Notice>
          {err && <ErrorNotice error={err} />}
          {err && (
            <Notice tone="warn" title="Does the iPhone still say “Restore in Progress”?">
              <p>Restart it before you try again. This erases nothing.</p>
              <Button kind="secondary" onClick={() => void restart()} disabled={!!activity}>
                Restart the iPhone
              </Button>
            </Notice>
          )}
          {restarted && (
            <Notice tone="ok" title="The iPhone is restarting">
              <p>Wait for the lock screen, unlock it, then try again below.</p>
            </Notice>
          )}
          <label className="field-label">
            {appName} messages newer than the backup will be lost. Type {RESTORE_PHRASE} to continue.
            <input className="input mono" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false} />
          </label>
          <div className="actions actions-sticky">
            <Button kind="primary" onClick={() => void restore()} disabled={typed.trim() !== RESTORE_PHRASE || !!activity}>
              Put the repaired chats on the iPhone
            </Button>
            <Button kind="quiet" onClick={onExit} disabled={!!activity}>
              Stop here
            </Button>
          </div>
        </>
      )}

      {phase === "nothing" && (
        <>
          <Notice tone="ok" title="Nothing to repair">
            <p>Every {appName} chat on this iPhone is numbered correctly, so ChatHaul did not restore anything. You can turn Find My iPhone back on.</p>
          </Notice>
          <div className="actions">
            <Button kind="primary" onClick={onExit}>
              Back to Start
            </Button>
          </div>
        </>
      )}

      {phase === "done" && (
        <>
          <Notice tone="ok" title="Restore finished; the iPhone is restarting">
            <p>Wait for the iPhone to restart, then unlock it and check these.</p>
          </Notice>
          <Steps
            items={[
              <>Open {appName} and a chat that had the problem. New messages belong at the bottom.</>,
              <>Ask someone to send you a message, and see that it arrives at the bottom too.</>,
              <>
                Turn <b>Find My iPhone</b> and <b>Stolen Device Protection</b> back on.
              </>,
            ]}
          />
          <div className="actions">
            <Button kind="primary" onClick={onExit}>
              Back to Start
            </Button>
          </div>
        </>
      )}
    </article>
  );
}
