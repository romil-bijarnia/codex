//! Restricted updates to a running turn's immutable settings snapshots.

use super::environment::ensure_configs_stay_owner_provided;
use super::environment::environment_has_full_disk_write;
use super::environment::validate_environment_configs;
use super::session::Session;
use super::session::SessionConfiguration;
use super::step_settings::ResolvedStepSettings;
use super::step_settings::StepSettingsConstraints;
use super::step_settings::StepSettingsUpdate;
use super::turn_context::TurnContext;
use crate::config::ConstraintResult;
use crate::environment_selection::validate_environment_ids_and_cwds;
use crate::state::RunningTask;
use codex_features::Feature;
use codex_protocol::config_types::CollaborationMode;
use codex_protocol::protocol::MultiAgentVersion;
use codex_protocol::protocol::TurnEnvironmentSelection;
use codex_protocol::protocol::TurnSettingsUpdate;
use codex_protocol::protocol::TurnSettingsUpdateOutcome;
use std::sync::Arc;
use tokio::sync::Notify;

mod confirmed;
pub(crate) use confirmed::ProposedSettings;
pub(crate) use confirmed::SettingsOutcome;

/// The running task and the settings its next model request will use.
/// A later task may reuse the turn context, but has its own completion signal.
pub(crate) struct LiveTurn {
    pub(crate) turn: Arc<TurnContext>,
    task_done: Arc<Notify>,
    pub(crate) current: Arc<ResolvedStepSettings>,
    pub(crate) subagent_limit: Option<usize>,
}

impl LiveTurn {
    pub(crate) fn matches_chat_effort(&self, chat: &CollaborationMode) -> bool {
        let current = self.current.selected_collaboration_mode();
        current.model() == chat.model()
            && current.settings.reasoning_effort == chat.settings.reasoning_effort
    }

    pub(super) fn matches(&self, task: &RunningTask) -> bool {
        Arc::ptr_eq(&self.task_done, &task.done)
            && Arc::ptr_eq(&self.turn, &task.turn_context)
            && !task.cancellation_token.is_cancelled()
    }
}

impl Session {
    pub(crate) async fn live_turn_settings(&self, turn_id: &str) -> Option<LiveTurn> {
        let active = self.active_turn.lock().await;
        let task = active.as_ref()?.task.as_ref()?;
        let turn = &task.turn_context;
        if turn.sub_id != turn_id || task.cancellation_token.is_cancelled() {
            return None;
        }
        // Read both values under the same lock used to apply a proposal.
        Some(LiveTurn {
            turn: Arc::clone(turn),
            task_done: Arc::clone(&task.done),
            current: turn.next_step_settings.load_full(),
            subagent_limit: match turn.multi_agent_version {
                MultiAgentVersion::Disabled => None,
                version => self
                    .services
                    .local_agent_runtime
                    .subagent_limit(&turn.config, version),
            },
        })
    }

    /// Only the captured task receives this update. Later spawns can inherit
    /// its new settings. Existing children and future root turns are unchanged.
    #[expect(
        clippy::await_holding_invalid_type,
        reason = "the final managed-policy check and active settings publication must remain atomic"
    )]
    pub(super) async fn apply_turn_settings(
        &self,
        turn_id: &str,
        update: TurnSettingsUpdate,
    ) -> TurnSettingsUpdateOutcome {
        let updates_model_settings = update.model.is_some()
            || update.effort.is_some()
            || update.summary.is_some()
            || update.service_tier.is_some();
        let requires_model_switching = updates_model_settings
            || (update.approvals_reviewer.is_none()
                && update.environments.is_none()
                && update.request_country.is_none());
        if requires_model_switching && !self.features.enabled(Feature::StepModelSwitching) {
            return TurnSettingsUpdateOutcome::Rejected {
                reason: "turn settings updates require the step_model_switching feature"
                    .to_string(),
            };
        }

        let Some(target) = self.live_turn_settings(turn_id).await else {
            return TurnSettingsUpdateOutcome::TargetUnavailable;
        };
        let turn_context = &target.turn;
        let current = &target.current;
        if update.service_tier.is_some()
            && let Some(reason) = crate::agent::host::service_tier_override_rejection(self)
        {
            return TurnSettingsUpdateOutcome::Rejected {
                reason: reason.into(),
            };
        }
        if update
            .model
            .as_ref()
            .is_some_and(|model| *model != current.model_info.slug)
            && turn_context
                .extension_data
                .get::<crate::agent::helper_daybreak::SavedIntent>()
                .is_some()
        {
            return TurnSettingsUpdateOutcome::Rejected {
                reason: "Change the model on the next turn when using a saved Daybreak choice"
                    .to_string(),
            };
        }
        let TurnSettingsUpdate {
            request_country,
            approvals_reviewer,
            environments: environment_requests,
            model,
            effort,
            summary,
            service_tier,
        } = update;
        let environments = environment_requests.map(|requests| {
            TurnEnvironmentSelection::select_all(requests, &self.services.selected_capability_roots)
        });
        let updates_step_settings =
            updates_model_settings || approvals_reviewer.is_some() || request_country.is_some();
        let update = StepSettingsUpdate {
            request_country,
            approvals_reviewer,
            model,
            effort,
            reasoning_summary: summary,
            service_tier,
            ..Default::default()
        };
        // Build the proposed model and reviewer settings.
        // Apply only the fields the caller supplied to the settings captured above. The task can
        // progress, finish, or be cancelled while this awaits; we don't hold the update locks here.
        let prepared = if updates_step_settings {
            let current_environments = self.services.turn_environments.selections();
            let proposed = environments.as_deref().unwrap_or(&current_environments);
            self.prepare_step_settings_activation(turn_context, current, &update, proposed)
                .await
                .map(Some)
        } else {
            Ok(None)
        };

        // Validate the environment configuration supplied in the update.
        let environment_config_validation = environments.as_deref().map(|environments| {
            validate_environment_configs(
                environments,
                &self.features,
                turn_context.config.spawn_environment_ids.as_deref(),
            )
        });

        // Confirm the task we originally targeted is still running.
        let active = self.active_turn.lock().await;
        let Some(task) = active.as_ref().and_then(|active| active.task.as_ref()) else {
            return TurnSettingsUpdateOutcome::TargetUnavailable;
        };
        if !target.matches(task) {
            return TurnSettingsUpdateOutcome::TargetUnavailable;
        }
        // Client submissions are serialized, but a confirmed tool call can
        // publish while another update is resolving its model outside the lock.
        if !Arc::ptr_eq(current, &task.turn_context.next_step_settings.load()) {
            return TurnSettingsUpdateOutcome::Rejected {
                reason: "Turn settings changed concurrently. Retry the update.".into(),
            };
        }
        let updated_settings = match prepared {
            Ok(settings) => settings,
            Err(reason) => return TurnSettingsUpdateOutcome::Rejected { reason },
        };
        let candidate_settings = updated_settings.as_ref().unwrap_or(current.as_ref());

        // Recheck the latest rules before applying the update.
        // Managed requirements can change during model lookup. Keep the live authorization and
        // safety checks together with applying the update under state and active_turn; no model
        // lookup or other preparation runs under these locks.
        let state = self.state.lock().await;
        // Environment configuration can arrive before its executor connects. If this update
        // omits environments, use what the running turn's manager knows now.
        let current_environments = self.services.turn_environments.selections();
        let proposed = environments.as_deref().unwrap_or(&current_environments);
        let validation = (|| {
            if let Some(configs) = environment_config_validation {
                validate_environment_ids_and_cwds(
                    &self.services.turn_environments.environment_manager(),
                    proposed
                        .iter()
                        .map(|selection| (selection.environment_id.as_str(), &selection.cwd)),
                )
                .map_err(|error| error.to_string())?;
                ensure_configs_stay_owner_provided(&current_environments, proposed)
                    .map_err(|error| error.to_string())?;
                configs.map_err(|error| error.to_string())?;
            }
            self.validate_active_step_settings(
                turn_context,
                candidate_settings,
                &state.session_configuration,
                proposed,
            )
            .map_err(|error| error.to_string())?;
            Ok::<_, String>(())
        })();
        if let Err(reason) = validation {
            return TurnSettingsUpdateOutcome::Rejected { reason };
        }

        // Save changed settings first. The manager then installs any new environment list before
        // waking waiting work. The next step cannot read either until we release this lock.
        if let Some(settings) = updated_settings {
            if settings.model_info.slug
                != task.turn_context.next_step_settings.load().model_info.slug
                && let Some(source) = self
                    .services
                    .thread_extension_data
                    .get::<super::turn_context::PredictionSource>()
            {
                source.invalidate_for_model_switch(&task.turn_context.sub_id);
            }
            task.turn_context
                .next_step_settings
                .store(Arc::new(settings));
        }
        if environments.is_some() {
            self.services.turn_environments.update_selections(proposed);
        }
        TurnSettingsUpdateOutcome::Applied
    }

    async fn prepare_step_settings_activation(
        &self,
        turn_context: &TurnContext,
        current: &ResolvedStepSettings,
        update: &StepSettingsUpdate,
        environments: &[TurnEnvironmentSelection],
    ) -> Result<ResolvedStepSettings, String> {
        let (requirements, overrides, trusted_guardian_reviewer) = {
            let state = self.state.lock().await;
            let configuration = &state.session_configuration;
            let stack = &configuration.original_config_do_not_use.config_layer_stack;
            (
                stack.requirements().clone(),
                configuration.model_info_overrides.clone(),
                configuration.trusted_guardian_reviewer,
            )
        };
        let constraints = StepSettingsConstraints {
            requirements: &requirements,
            guardian_approval_enabled: self.features.enabled(Feature::GuardianApproval),
            trusted_guardian_reviewer,
            has_full_disk_write_access: any_environment_has_full_disk_write(
                turn_context,
                environments,
            ),
        };
        let settings = current
            .apply_update(
                update,
                &constraints,
                self.services.models_manager.as_ref(),
                &overrides,
                &self.features,
            )
            .await
            .map_err(|error| error.to_string())?;
        // Changes to the selected model or reviewer must also satisfy the
        // policy that continues to apply to this turn's MCP actions.
        if update.approvals_reviewer.is_some() || update.model.is_some() {
            let requirements = turn_context.config.config_layer_stack.requirements();
            requirements
                .approvals_reviewer
                .can_set(&settings.approvals_reviewer())
                .map_err(|error| error.to_string())?;
        }
        Ok(settings)
    }

    /// Rechecks ordinary managed authorization after asynchronous resolution.
    /// Unlike the temporary legacy-turn check, these requirements also apply
    /// once all execution consumers read their captured `StepContext`.
    pub(super) fn validate_active_step_settings(
        &self,
        turn_context: &TurnContext,
        settings: &ResolvedStepSettings,
        configuration: &SessionConfiguration,
        environments: &[TurnEnvironmentSelection],
    ) -> ConstraintResult<()> {
        let requirements = configuration
            .original_config_do_not_use
            .config_layer_stack
            .requirements();
        settings.revalidate(&StepSettingsConstraints {
            requirements,
            guardian_approval_enabled: self.features.enabled(Feature::GuardianApproval),
            trusted_guardian_reviewer: configuration.trusted_guardian_reviewer,
            has_full_disk_write_access: any_environment_has_full_disk_write(
                turn_context,
                environments,
            ),
        })
    }
}

fn any_environment_has_full_disk_write(
    turn: &TurnContext,
    environments: &[TurnEnvironmentSelection],
) -> bool {
    let fallback = turn.config.permissions.permission_profile();
    let mut known = environments
        .iter()
        .filter_map(|environment| environment_has_full_disk_write(environment, fallback));
    match known.next() {
        Some(first) => first || known.any(|full_write| full_write),
        None => fallback
            .file_system_sandbox_policy()
            .has_full_disk_write_access(),
    }
}

#[cfg(test)]
#[path = "step_activation_tests.rs"]
mod tests;
