//! Conservative cold recovery of the retained-tree transaction.
use super::super::tree::{fingerprint, is_dir, Result};
use super::journal::{self, Plan, Terminal};
use super::layout::{rename, FixtureInstall};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Recovery {
    NothingToDo,
    Confirmed,
    RolledBack,
}

struct Layout {
    current: bool,
    previous: bool,
    staged: bool,
    failed: bool,
}

impl Layout {
    fn read(install: &FixtureInstall, plan: &Plan) -> Result<Self> {
        Ok(Self {
            current: is_dir(&install.current())?,
            previous: is_dir(&install.previous())?,
            staged: is_dir(&install.staged(plan))?,
            failed: is_dir(&install.failed())?,
        })
    }

    fn state(&self) -> (bool, bool, bool, bool) {
        (self.current, self.previous, self.staged, self.failed)
    }
}

fn check_previous(install: &FixtureInstall, plan: &Plan) -> Result<()> {
    if fingerprint(&install.previous())? != plan.previous_hash {
        return Err("retained predecessor changed; recovery HOLD".into());
    }
    Ok(())
}

fn check_restored(install: &FixtureInstall, plan: &Plan) -> Result<()> {
    if fingerprint(&install.current())? != plan.previous_hash {
        return Err("restored predecessor identity mismatch".into());
    }
    Ok(())
}

fn rollback(install: &FixtureInstall, plan: &Plan, layout: &Layout) -> Result<()> {
    match layout.state() {
        (true, false, true, false) | (true, false, false, true) => check_restored(install, plan)?,
        (false, true, true, false) | (false, true, false, true) => {
            check_previous(install, plan)?;
            rename(&install.previous(), &install.current())?;
        }
        (true, true, false, false) => {
            check_previous(install, plan)?;
            rename(&install.current(), &install.failed())?;
            rename(&install.previous(), &install.current())?;
        }
        _ => return Err("ambiguous installation layout; recovery HOLD".into()),
    }
    check_restored(install, plan)
}

pub(super) fn archive(
    install: &FixtureInstall,
    plan: &Plan,
    terminal: Terminal,
) -> Result<Recovery> {
    let layout = Layout::read(install, plan)?;
    let result = match terminal {
        Terminal::Confirmed if layout.state() == (true, true, false, false) => {
            install.verify_current(plan)?;
            check_previous(install, plan)?;
            Recovery::Confirmed
        }
        Terminal::RolledBack
            if matches!(
                layout.state(),
                (true, false, true, false) | (true, false, false, true)
            ) =>
        {
            check_restored(install, plan)?;
            Recovery::RolledBack
        }
        _ => return Err("terminal journal conflicts with physical layout".into()),
    };
    rename(&install.active(), &install.history(plan))?;
    Ok(result)
}

pub(super) fn recover(install: &FixtureInstall) -> Result<Recovery> {
    if !is_dir(&install.active())? {
        if !is_dir(&install.current())? {
            return Err("no current tree or recovery transaction".into());
        }
        return Ok(Recovery::NothingToDo);
    }
    let plan = install.plan()?;
    if let Some(terminal) = journal::terminal(&install.active(), &plan)? {
        return archive(install, &plan, terminal);
    }
    rollback(install, &plan, &Layout::read(install, &plan)?)?;
    journal::mark(&install.active(), &plan, Terminal::RolledBack)?;
    archive(install, &plan, Terminal::RolledBack)
}
