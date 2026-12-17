//! Run tools under the execution environment's selected filesystem and network policy.
use crate::tools::network_approval::ActiveNetworkApproval;
use crate::tools::network_approval::DeferredNetworkApproval;
use crate::tools::network_approval::NetworkApprovalSpec;
use crate::tools::network_approval::begin_network_approval;
use crate::tools::network_approval::finish_deferred_network_approval;
use crate::tools::sandboxing::SandboxAttempt;
use crate::tools::sandboxing::SandboxOverride;
use crate::tools::sandboxing::ToolCtx;
use crate::tools::sandboxing::ToolError;
use crate::tools::sandboxing::ToolRuntime;
use codex_sandboxing::SandboxManager;
use codex_sandboxing::SandboxSelection;
use codex_sandboxing::SandboxType;
use codex_utils_path_uri::PathConvention;
use std::sync::Arc;

pub(crate) struct ToolOrchestrator;

pub(crate) struct OrchestratorRunResult<Out> {
    pub output: Out,
    pub deferred_network_approval: Option<DeferredNetworkApproval>,
}

impl ToolOrchestrator {
    pub fn new() -> Self {
        Self
    }

    async fn run_attempt<Rq, Out, T>(
        tool: &mut T,
        req: &Rq,
        tool_ctx: &ToolCtx,
        attempt: &SandboxAttempt<'_>,
        network_approval_spec: Option<NetworkApprovalSpec>,
    ) -> (Result<Out, ToolError>, Option<DeferredNetworkApproval>)
    where
        T: ToolRuntime<Rq, Out>,
    {
        let network_approval = match begin_network_approval(
            &tool_ctx.session,
            &tool_ctx.step_context.turn,
            &tool_ctx.step_context.environments,
            attempt.enforce_managed_network,
            network_approval_spec,
        )
        .await
        {
            Ok(network_approval) => network_approval,
            Err(err) => return (Err(err), None),
        };

        let attempt_tool_ctx = ToolCtx {
            session: tool_ctx.session.clone(),
            step_context: Arc::clone(&tool_ctx.step_context),
            cancellation_token: tool_ctx.cancellation_token.clone(),
            call_id: tool_ctx.call_id.clone(),
            tool_name: tool_ctx.tool_name.clone(),
        };
        let attempt_with_network_approval = SandboxAttempt {
            network_denial_cancellation_token: network_approval
                .as_ref()
                .map(ActiveNetworkApproval::cancellation_token),
            network_proxy: network_approval
                .as_ref()
                .map(ActiveNetworkApproval::execution_proxy),
            ..*attempt
        };
        let run_result = tool
            .run(req, &attempt_with_network_approval, &attempt_tool_ctx)
            .await;

        let Some(network_approval) = network_approval else {
            return (run_result, None);
        };

        let deferred = Some(network_approval.into_deferred());
        if run_result.is_err() {
            let finalize_result = finish_deferred_network_approval(deferred);
            if let Err(err) = finalize_result {
                return (Err(err), None);
            }
            return (run_result, None);
        }
        (run_result, deferred)
    }

    pub async fn run<Rq, Out, T>(
        &mut self,
        tool: &mut T,
        req: &Rq,
        tool_ctx: &ToolCtx,
    ) -> Result<OrchestratorRunResult<Out>, ToolError>
    where
        T: ToolRuntime<Rq, Out>,
    {
        let environment = tool.turn_environment(req);
        // Keep :slash_tmp restrictions when the executor path convention is unknown.
        let sandbox_manager = SandboxManager::new().with_executor_path_convention(
            environment
                .executor_path_convention()
                .unwrap_or(PathConvention::Posix),
        );
        #[cfg(target_os = "macos")]
        let sandbox_manager = sandbox_manager.with_allowed_symlinked_codex_home(
            environment
                .environment()
                .local_runtime_paths()
                .and_then(|paths| paths.allowed_symlinked_codex_home.clone()),
        );
        let sandbox_config = environment.config();
        let workspace_roots = environment.workspace_roots();
        let executor_managed_process_sandbox = tool.uses_executor_managed_process_sandbox(req);
        let permission_profile = environment.permission_profile();
        let permissions = if executor_managed_process_sandbox {
            // Executor-native roots remain symbolic until the executor applies its own sandbox.
            permission_profile.clone()
        } else {
            environment.permission_profile_with_workspace_roots()
        };
        let turn = &tool_ctx.step_context.turn;
        let network_spec = tool.network_approval_spec(req, tool_ctx);
        let managed_network = turn.network_for(permission_profile).is_some()
            || sandbox_config
                .network_policy
                .as_ref()
                .is_some_and(|policy| policy.requires_proxy)
            || network_spec
                .as_ref()
                .is_some_and(|spec| spec.network.is_some());
        let preference = tool.sandbox_preference();
        let sandbox_requested =
            sandbox_manager.should_sandbox(&permissions, preference, managed_network);
        let sandbox_cwd = tool
            .sandbox_cwd(req)
            .cloned()
            .unwrap_or_else(|| environment.cwd().clone());
        let windows_sandbox_type = codex_protocol::sandbox::effective_windows_sandbox_type(
            sandbox_config.windows_sandbox_type,
            sandbox_config.windows_sandbox_level,
        );
        if sandbox_requested
            && !executor_managed_process_sandbox
            && sandbox_manager.select_initial(
                &permissions,
                preference,
                windows_sandbox_type,
                managed_network,
            ) == SandboxType::None
        {
            return Err(ToolError::Rejected(
                "The selected permission profile requires an unavailable sandbox.".into(),
            ));
        }
        // Run once with the selected authority. A denial must not start an
        // unrestricted retry, even in the owner's no-prompt harness.
        let attempt = SandboxAttempt {
            sandbox_override: SandboxOverride::NoOverride,
            local_selection: SandboxSelection::Platform {
                preference,
                windows_sandbox: windows_sandbox_type,
            },
            sandbox_requested,
            permissions: &permissions,
            exec_server_permissions: permission_profile,
            enforce_managed_network: managed_network,
            manager: &sandbox_manager,
            sandbox_cwd: &sandbox_cwd,
            workspace_roots,
            sandbox_exe: if cfg!(windows) {
                turn.config.codex_self_exe.as_ref()
            } else {
                turn.config.codex_linux_sandbox_exe.as_ref()
            },
            use_legacy_landlock: sandbox_config.use_legacy_landlock,
            windows_sandbox_type,
            windows_sandbox_level: sandbox_config.windows_sandbox_level,
            network_denial_cancellation_token: None,
            network_proxy: None,
        };
        let (output, deferred_network_approval) =
            Self::run_attempt(tool, req, tool_ctx, &attempt, network_spec).await;
        Ok(OrchestratorRunResult {
            output: output?,
            deferred_network_approval,
        })
    }
}
