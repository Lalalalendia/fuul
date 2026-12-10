//! Original UniversalWorker._execute_task strategy and task factory names.
use crate::types::{Error, Result};
use serde_json::{json, Value};

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Kind {
    Single,
    Batch,
    Chunk,
    Glossary,
    Context,
    RawText,
    Hello,
    Verify,
}

impl Kind {
    pub(super) fn parse(task: &str) -> Result<Self> {
        match task {
            "epub" => Ok(Self::Single),
            "epub_batch" => Ok(Self::Batch),
            "epub_chunk" => Ok(Self::Chunk),
            "glossary_batch_task" => Ok(Self::Glossary),
            "chapter_context_task" => Ok(Self::Context),
            "raw_text_translation" => Ok(Self::RawText),
            "hello_task" => Ok(Self::Hello),
            "repair_verify_task" => Ok(Self::Verify),
            _ => Err(Error::InvalidConfiguration),
        }
    }

    fn processor(self) -> &'static str {
        match self {
            Self::Single => "EpubSingleFileProcessor",
            Self::Batch => "EpubBatchProcessor",
            Self::Chunk => "EpubChunkProcessor",
            Self::Glossary => "GlossaryBatchProcessor",
            Self::Context => "ChapterContextProcessor",
            Self::RawText => "RawTextProcessor",
            Self::Hello => "HelloTaskProcessor",
            Self::Verify => "RepairVerifyProcessor",
        }
    }

    pub(super) fn epub(self) -> bool {
        matches!(self, Self::Single | Self::Batch | Self::Chunk)
    }

    pub(super) fn available(self) -> bool {
        self.epub() || self == Self::Verify
    }
}

pub(super) struct Strategy {
    pub kind: Kind,
    failures: u64,
    pub stream: bool,
    log: bool,
}

impl Strategy {
    pub(super) fn choose(task: &str, failures: u64) -> Result<Self> {
        let kind = Kind::parse(task)?;
        let default = !matches!(kind, Kind::Batch | Kind::Chunk | Kind::Verify);
        let big = matches!(kind, Kind::Single | Kind::Glossary | Kind::Context);
        let (flip, log) = if big {
            ((failures / 2) % 2 != 0, failures >= 2)
        } else {
            (failures % 2 != 0, failures > 0)
        };
        Ok(Self {
            kind,
            failures,
            stream: default ^ flip,
            log,
        })
    }

    pub(super) fn data(&self) -> Value {
        json!({"processor":self.kind.processor(),"stream":self.stream,
            "attempt":self.failures.saturating_add(1),"log_strategy":self.log})
    }
}

/// Pure original factory/worker decision; unknown types fail closed.
pub fn strategy(task: &str, failures: u64) -> Result<Value> {
    Ok(Strategy::choose(task, failures)?.data())
}
