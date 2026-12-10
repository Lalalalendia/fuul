use crate::{
    semantic_audit, targeted_repair,
    types::{Execution, Request, Result},
    KeyLease,
};
use fuul_provider_core::transport::Attempt;
use serde_json::{json, Value};

pub(super) struct Reply {
    pub calls: usize,
    role: &'static str,
    raw: Value,
}
impl Reply {
    pub fn audit() -> Self {
        Self {
            calls: 0,
            role: "semantic_audit",
            raw: json!({"findings":[]}),
        }
    }
    pub fn repair(slot: &str) -> Self {
        Self {
            calls: 0,
            role: "targeted_repair",
            raw: json!({"repairs":[{"target_slot_id":slot,"replacement":"Он вошёл в комнату."}]}),
        }
    }
    async fn respond(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        assert_eq!(request.role, self.role);
        lease
            .execute_with(request, |_| {
                self.calls += 1;
                let raw = self.raw.to_string();
                async move {
                    Ok(Attempt {
                        http_status: Some(200),
                        auth_verified: true,
                        outcome: json!({"status":"ok","text":raw}),
                    })
                }
            })
            .await
    }
}
impl semantic_audit::Sender for Reply {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        self.respond(lease, request).await
    }
}
impl targeted_repair::Sender for Reply {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        self.respond(lease, request).await
    }
}
