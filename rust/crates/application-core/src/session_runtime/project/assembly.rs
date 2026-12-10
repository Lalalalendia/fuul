//! Assemble complete emergency generations only after all workers joined.
use super::ProjectDriver;
use crate::{
    session_runtime::snapshot::wall_time,
    types::{Error, Result},
};
use fuul_source_core::chapter_context::sha;
use fuul_storage_core::queue::{AssemblyTarget, Queue};
use serde_json::json;

impl ProjectDriver {
    pub(super) fn finish_chunks(&self, queue: &Queue) -> Result<()> {
        for set in queue.ready_chunk_sets().map_err(|_| Error::Storage)? {
            if set.epub() != self.epub
                || !self.settings.provider_suffixes[set.provider()].is_string()
            {
                return Err(Error::InvalidConfiguration);
            }
            let identity = sha(&json!(["assembled", set.task_ids()]).to_string());
            let id = format!("fuul-assembled:{identity}");
            queue
                .assemble_chunks(
                    &set,
                    AssemblyTarget {
                        project: &self.project,
                        output_directory: &self.settings.output_directory,
                        provider_suffixes: &self.settings.provider_suffixes,
                        completed_id: &id,
                        overwrite: self.settings.overwrite,
                        now: wall_time()?,
                    },
                )
                .map_err(|_| Error::Storage)?
                .ok_or(Error::Storage)?;
        }
        Ok(())
    }
}
