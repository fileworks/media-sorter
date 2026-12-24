//! Ask before the window closes while the engine is working.
//!
//! A cancelled task finishes the file it is transferring. A confirmed close
//! therefore cancels first and lets the window go once the task has ended.
use std::sync::Mutex;
use std::time::Duration;

use serde::Deserialize;

use super::ApiSession;

/// The close request runs on the desktop thread, so the probe must be short.
const PROBE_TIMEOUT: Duration = Duration::from_secs(2);

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum EngineWork {
    Idle,
    Busy {
        task_id: String,
    },
    /// No usable answer. A busy engine can be slow, so this is never "idle".
    Unknown,
}

#[derive(Deserialize)]
struct ActiveTask {
    task_id: String,
}

fn parse_active_task(body: &str) -> EngineWork {
    match serde_json::from_str::<Option<ActiveTask>>(body) {
        Ok(None) => EngineWork::Idle,
        Ok(Some(task)) => EngineWork::Busy {
            task_id: task.task_id,
        },
        Err(_) => EngineWork::Unknown,
    }
}

pub(super) fn engine_work(session: &ApiSession) -> EngineWork {
    let url = format!("http://127.0.0.1:{}/api/health/active-task", session.port);
    let response = ureq::get(&url)
        .header("X-MediaSorter-Capability", &session.capability)
        .config()
        .timeout_global(Some(PROBE_TIMEOUT))
        .build()
        .call();
    match response.map(|mut response| response.body_mut().read_to_string()) {
        Ok(Ok(body)) => parse_active_task(&body),
        _ => EngineWork::Unknown,
    }
}

/// Best effort and idempotent; the caller repeats it until the task has ended.
pub(super) fn request_cancel(session: &ApiSession, task_id: &str) {
    // This route cancels a task of any kind by its identity.
    let url = format!(
        "http://127.0.0.1:{}/api/sorting/{}/cancel",
        session.port, task_id
    );
    let _ = ureq::post(&url)
        .header("X-MediaSorter-Capability", &session.capability)
        .config()
        .timeout_global(Some(PROBE_TIMEOUT))
        .build()
        .send_empty();
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Question {
    StopTask,
    /// The task was already asked to stop and has not ended yet.
    QuitNow,
}

impl Question {
    /// Message, confirming button and declining button, in the interface's language.
    pub(super) fn text(self, german: bool) -> (&'static str, &'static str, &'static str) {
        match self {
            Question::StopTask if german => (
                "MediaSorter arbeitet noch.\n\nBeim Beenden stellt es die laufende Datei fertig \
                 und hält dann an. Alle übrigen Dateien bleiben, wo sie sind.",
                "Anhalten und beenden",
                "Weiterarbeiten",
            ),
            Question::QuitNow if german => (
                "MediaSorter stellt noch die laufende Datei fertig.\n\nWenn du jetzt beendest, \
                 wird diese Datei beim nächsten Start von MediaSorter geprüft.",
                "Jetzt beenden",
                "Warten",
            ),
            Question::StopTask => (
                "MediaSorter is still working.\n\nIf you quit, it finishes the file in \
                 progress and then stops. Files it has not reached stay where they are.",
                "Stop and quit",
                "Keep working",
            ),
            Question::QuitNow => (
                "MediaSorter is still finishing the current file.\n\nIf you quit now, that \
                 file is checked the next time MediaSorter starts.",
                "Quit now",
                "Wait",
            ),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Decision {
    Close,
    Ask(Question),
    /// A question is already on screen.
    Wait,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
enum Phase {
    #[default]
    Open,
    Asking,
    Stopping,
}

#[derive(Default)]
pub(super) struct CloseGuard(Mutex<Phase>);

impl CloseGuard {
    pub(super) fn request(&self, work: &EngineWork) -> Decision {
        if *work == EngineWork::Idle {
            return Decision::Close;
        }
        let mut phase = self.0.lock().expect("close guard mutex");
        let question = match *phase {
            Phase::Open => Question::StopTask,
            Phase::Stopping => Question::QuitNow,
            Phase::Asking => return Decision::Wait,
        };
        *phase = Phase::Asking;
        Decision::Ask(question)
    }

    pub(super) fn answer(&self, question: Question, quit: bool) {
        *self.0.lock().expect("close guard mutex") = match (question, quit) {
            (Question::StopTask, false) => Phase::Open,
            _ => Phase::Stopping,
        };
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn busy() -> EngineWork {
        EngineWork::Busy {
            task_id: "task-1".into(),
        }
    }

    #[test]
    fn only_an_explicit_null_means_the_engine_is_idle() {
        assert_eq!(parse_active_task("null"), EngineWork::Idle);
        assert_eq!(
            parse_active_task(r#"{"task_id":"task-1","operation_kind":"sort"}"#),
            busy()
        );
        for body in ["", "{}", "<html>", r#"{"error":"x"}"#] {
            assert_eq!(parse_active_task(body), EngineWork::Unknown);
        }
    }

    #[test]
    fn an_idle_engine_closes_without_a_question() {
        assert_eq!(
            CloseGuard::default().request(&EngineWork::Idle),
            Decision::Close
        );
    }

    #[test]
    fn a_busy_or_silent_engine_asks_once() {
        for work in [busy(), EngineWork::Unknown] {
            let guard = CloseGuard::default();
            assert_eq!(guard.request(&work), Decision::Ask(Question::StopTask));
            assert_eq!(guard.request(&work), Decision::Wait);
        }
    }

    #[test]
    fn declining_keeps_the_window_guarded() {
        let guard = CloseGuard::default();
        guard.request(&busy());
        guard.answer(Question::StopTask, false);
        assert_eq!(guard.request(&busy()), Decision::Ask(Question::StopTask));
    }

    #[test]
    fn closing_again_while_the_task_stops_offers_to_quit_now() {
        let guard = CloseGuard::default();
        guard.request(&busy());
        guard.answer(Question::StopTask, true);
        assert_eq!(guard.request(&busy()), Decision::Ask(Question::QuitNow));
        guard.answer(Question::QuitNow, false);
        assert_eq!(guard.request(&busy()), Decision::Ask(Question::QuitNow));
        assert_eq!(guard.request(&EngineWork::Idle), Decision::Close);
    }
}
