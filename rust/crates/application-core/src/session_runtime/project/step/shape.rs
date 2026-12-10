//! Pure request assembly from current manager-owned scope.
use super::{super::ProjectDriver, prepare::Prepared};
use crate::{
    chapter_finalize::LocalChapter, chapter_primary::PrimaryChapter,
    chapter_publish::PublishChapter, types::Request, worker_dispatch::WorkerStep,
};
use fuul_source_core::epub_batch::BatchGlossary;

impl ProjectDriver {
    pub(super) fn input<'a>(
        &'a self,
        task: &'a str,
        worker: &'a str,
        request: Request<'a>,
        prepared: &'a Prepared,
        context: &'a BatchGlossary<'a>,
        now: f64,
    ) -> WorkerStep<'a> {
        let settings = &self.settings;
        let primary = PrimaryChapter {
            publication: PublishChapter {
                local: LocalChapter {
                    parent: task,
                    worker: worker,
                    source_hash: "",
                    chapter_no: prepared.number,
                    document: "",
                    glossary: &prepared.glossary,
                    review_directory: &self.project,
                },
                project: &self.project,
                output_directory: &settings.output_directory,
                suffix: &settings.suffix,
                provider: Some(&settings.provider),
                overwrite: settings.overwrite,
                now,
            },
            request,
            job: "j0",
            custom_prompt: &settings.custom_prompt,
            glossary_context: &prepared.prompt,
        };
        WorkerStep {
            primary,
            epub: &self.epub,
            context,
            completed_ids: &prepared.children,
            split: prepared.split.map(|target| (target, "split")),
        }
    }
}
