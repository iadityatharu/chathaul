import { useState } from "react";
import { asEngineError } from "../engine";
import { formatCount, useApp } from "../store";
import type { ConvertResult, EngineError } from "../types";
import { Button, Check, Choice, ErrorNotice, Notice, ProgressBar, Steps } from "../components/ui";

// The engine refuses these steps without the exact phrase, so the person types it here.
const RESTORE_PHRASE = "RESTORE MY IPHONE";
const ROLLBACK_PHRASE = "ROLL BACK MY IPHONE";

type Phase = "options" | "running" | "verify" | "failed";

export function TransferStep({
  onDone,
  onBackupAgain,
  defaultMode = "text",
}: {
  onDone: (mediaPending: boolean) => void;
  onBackupAgain: () => void;
  defaultMode?: "text" | "media";
}) {
  const { state, run, activity, app, appName } = useApp();
  const business = app === "business"; // its convert also validates, and its restore also injects
  const hasMedia = !!state?.stages.media;
  const [mode, setMode] = useState<"text" | "media">(hasMedia ? defaultMode : "text");
  const [systemMsgs, setSystemMsgs] = useState(false);
  const [findMyOff, setFindMyOff] = useState(false);
  const [phase, setPhase] = useState<Phase>("options");
  const [err, setErr] = useState<EngineError | null>(null);
  const [typed, setTyped] = useState("");
  const [result, setResult] = useState<ConvertResult | null>(null);
  const [usedSystem, setUsedSystem] = useState(false);
  const [rolledBack, setRolledBack] = useState(false);
  // "Put the iPhone back" only makes sense once a restore has actually touched the iPhone.
  const [restoreRan, setRestoreRan] = useState<boolean>(!!state?.stages.ios_restore);

  const start = async (system = false) => {
    setErr(null);
    setPhase("running");
    setUsedSystem(system);
    try {
      const conv = await run<ConvertResult>(
        "convert",
        { media: mode === "media", include_system: systemMsgs && !business },
        { label: business ? "Converting and checking chats" : "Converting chats" }
      );
      setResult(conv);
      if (!business) await run("inject", {}, { label: "Adding chats to the iPhone backup", stages: ["inject"] });
      setRestoreRan(true);
      await run("ios.restore", { confirm: phrase, system }, { label: "Restoring to the iPhone", stages: ["ios_restore"] });
      setPhase("verify");
    } catch (e) {
      setErr(asEngineError(e));
      setPhase("failed");
    }
  };

  const restoreOnly = async (system: boolean) => {
    setErr(null);
    setPhase("running");
    setUsedSystem(system);
    setRestoreRan(true);
    try {
      await run("ios.restore", { confirm: phrase, system }, { label: "Restoring to the iPhone", stages: ["ios_restore"] });
      setPhase("verify");
    } catch (e) {
      setErr(asEngineError(e));
      setPhase("failed");
    }
  };

  const rollback = async () => {
    setErr(null);
    setPhase("running");
    try {
      await run("ios.rollback", { confirm: phrase, system: usedSystem }, { label: "Putting the iPhone back", stages: ["ios_rollback"] });
      setRolledBack(true);
      setPhase("failed");
    } catch (e) {
      setErr(asEngineError(e));
      setPhase("failed");
    }
  };

  const phrase = typed.trim();
  const phraseInput = (
    <label className="field-label">
      Everything newer than the backup, in any app on the iPhone, will be lost. Type {RESTORE_PHRASE} to move the chats
      {restoreRan ? `, or ${ROLLBACK_PHRASE} to undo` : ""}.
      <input className="input mono" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false} />
    </label>
  );

  const running = phase === "running";
  const optionsSummary = `Options: ${mode === "media" ? "chats and media (experimental)" : "chats only (recommended)"}${systemMsgs ? ", with group events" : ""}`;
  // Apple refused the restore outright: nothing on the iPhone changed, so there is nothing to put back.
  const refusedByFindMy = err?.code === "find_my";

  return (
    <article className="screen">
      <h1>Move the chats across</h1>

      {phase === "options" && (
        <>
          <p className="lede">
            ChatHaul writes your Android chats into {appName}’s database inside the iPhone backup, then restores that
            backup. The iPhone restarts once.
          </p>

          {business && (
            <Notice tone="warn" title="Not yet proven for WhatsApp Business">
              <p>ChatHaul’s developers have not run this transfer on real phones. Make an iCloud backup in WhatsApp Business on the iPhone first, as a second way back.</p>
            </Notice>
          )}
          <Notice tone="warn" title="Before you start: turn off Find My iPhone">
            <p>Apple refuses to restore any backup while it is on. Turn it back on as soon as the transfer is done.</p>
            <Steps
              items={[
                <>
                  On the iPhone: <b>Settings</b> › your name › <b>Find My</b> › <b>Find My iPhone</b> › off. It asks for your Apple ID password.
                </>,
                <>Leave the iPhone unlocked and plugged in until it has restarted.</>,
              ]}
            />
            <p className="aside">Greyed out? Settings › Screen Time › Content &amp; Privacy Restrictions › Location Services must be set to “Allow changes”.</p>
          </Notice>
          <Check checked={findMyOff} onChange={setFindMyOff} label="Find My iPhone is off" detail="Tick this once you have switched it off on the iPhone." />

          {phraseInput}

          <div className="actions actions-sticky">
            <Button kind="primary" onClick={() => start(false)} disabled={!findMyOff || phrase !== RESTORE_PHRASE}>
              Move the chats to the iPhone
            </Button>
          </div>

          <details className="steps-disclosure" open={hasMedia || undefined}>
            <summary>{optionsSummary}</summary>
            <Choice
              name="mode"
              value={mode}
              onChange={(v) => setMode(v as "text" | "media")}
              options={[
                { value: "text", label: "Chats only", detail: `Recommended first. Messages, groups, names and dates.${business ? "" : " Verified on real devices."}` },
                {
                  value: "media",
                  label: "Chats and media",
                  detail: hasMedia
                    ? "Experimental: in testing so far, media arrived as placeholders that would not open. Run chats-only first, then try this."
                    : "Not available: media wasn’t copied from the Android phone. Move the chats now; you can add media later from the Done screen.",
                  disabled: !hasMedia,
                },
              ]}
            />
            {!business && <Check checked={systemMsgs} onChange={setSystemMsgs} label="Include group events" detail="“X joined”, “Y changed the subject” and similar. Off by default; the messages themselves are unaffected." />}
          </details>
        </>
      )}

      {running && activity && (
        <>
          <ProgressBar pct={activity.pct} label={activity.cmd === "ios.restore" || activity.cmd === "ios.rollback" ? `${activity.label} — do not unplug the iPhone` : activity.label} />
          {activity.lastLog && <p className="aside">{activity.lastLog}</p>}
          {result && <p className="aside">{formatCount(result.messages_written)} messages written{result.media ? `, ${formatCount(result.media_linked)} media files attached` : ""}.</p>}
        </>
      )}

      {phase === "verify" && (
        <>
          <Notice tone="ok" title="Restore finished; the iPhone is restarting">
            <p>Wait for the iPhone to restart — usually one to three minutes — then unlock it and open {appName}. Groups appear straight away; some one-to-one chats only appear in the list after the next message arrives, but their history is there.</p>
          </Notice>
          {result && (
            <p>
              {formatCount(result.messages_written)} messages went across{result.messages_skipped_duplicate ? ` (${formatCount(result.messages_skipped_duplicate)} were already on the iPhone)` : ""}.
            </p>
          )}
          <h2>Once {appName} is open: can you see your chats?</h2>
          <div className="actions">
            <Button kind="primary" onClick={() => onDone(mode === "text" && hasMedia)}>
              Yes, I can see them
            </Button>
            <Button kind="secondary" onClick={() => setPhase("failed")}>
              No, they’re missing
            </Button>
          </div>
          <p className="aside">Take your time — nothing happens until you choose.</p>
        </>
      )}

      {phase === "failed" && (
        <>
          {err && <ErrorNotice error={err} />}
          {rolledBack && <Notice tone="ok" title="The iPhone was put back to how it was before the transfer" />}
          {!err && !rolledBack && (
            <Notice tone="warn" title={`The restore ran, but ${appName} doesn’t show the chats`}>
              <p>
                Nothing is lost — the Android phone still has everything. First, on the iPhone force-quit {appName} and open it again; chats can take a minute to appear.{" "}
                {business
                  ? "If it offers to recover or reset the chat history, don’t accept: put the iPhone back below instead."
                  : "Still missing? Try the fuller restore below: it restores the same backup once more, including iOS settings, and takes longer. This path has not been tested on real devices yet."}
              </p>
            </Notice>
          )}
          {phraseInput}
          <div className="actions actions-wrap">
            {err?.code === "backup_too_old" ? (
              <Button kind="primary" onClick={onBackupAgain} disabled={running}>
                Back up the iPhone again
              </Button>
            ) : refusedByFindMy || (!err && !rolledBack && !business) ? (
              <Button kind="primary" onClick={() => restoreOnly(err ? usedSystem : true)} disabled={running || phrase !== RESTORE_PHRASE}>
                {refusedByFindMy ? "Find My is off now, restore again" : "Try the fuller restore"}
              </Button>
            ) : (
              <Button kind="primary" onClick={() => setPhase("options")} disabled={running}>
                Change options and try again
              </Button>
            )}
            {!rolledBack && restoreRan && !refusedByFindMy && (
              <Button kind="secondary" onClick={rollback} disabled={running || phrase !== ROLLBACK_PHRASE}>
                Put the iPhone back how it was
              </Button>
            )}
          </div>
          <p className="aside">The console (top right) has the full log. Read it before you share it with anyone.</p>
        </>
      )}
    </article>
  );
}
