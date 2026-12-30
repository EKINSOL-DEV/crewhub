/* `@crewhub/plugin-sdk/pages` (CL-860): what the pages of a built-in plugin share with the app, besides the SDK itself. For the plugins of this program only: it is not part of the promise to outside
   plugins, and it may change with the app. No new components: each name is the app's own. */
export * from "./sdk";
export { useCore, useT } from "./builtinPage";
export { lazy, Suspense, useLayoutEffect } from "react";
export { useInfiniteQuery, useQuery } from "@tanstack/react-query";
export type { ComponentType, CSSProperties, MouseEvent, ReactNode, RefObject } from "react";
export { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

// who and where
export { useAgentNames } from "../api/automations";
export { useProjectLeads } from "../api/agents";
export { useProjectLabels } from "../api/labels";
export { useProjectTypes } from "../api/projectTypes";
export { useAuthed } from "../api/session";
export { useProjectsAuthed } from "../components/board/queries";
export { useSession } from "../state/session";

// reading and writing: the query keys core's live events refresh, and the rules for an error
export { isConflict } from "../api/errors";
export { ApiError, retryOnce } from "../api/client";
export { automationKeys, featureStateKeys, scheduledKeys, threadKeys } from "../api/keys";

// the page around the content
export { ArchivedBanner, ProjectLookupError, useProjectState } from "../components/board/ArchivedProject";
export { ProjectTabs } from "../components/board/ProjectHeader";
export { Crumbs } from "../components/Crumbs";
export { useProjectPageCrumbs } from "../components/projectCrumbs";
export { ProjectNotFound } from "../components/ProjectNotFound";
export { ScheduledMissing } from "../components/MissingHint";
export { Time } from "../components/Time";
export { Avatar } from "../components/Avatar";
export { FeatureOff } from "../components/board/FeatureOff";
export { Linkified } from "../components/ticket/Rich";
export { TicketKeyChips, useTicketsFirst } from "../components/ticket/TicketKeyLink";
export { Ask } from "../components/ticket/Removal";
export { useDebounced } from "../components/ticket/TicketPicker";
export { FieldError, isSendChord } from "../components/primitives";
export { formatDay, formatFuture } from "../lib/time";
export { LoadError } from "../components/LoadError";
export { Notice, Unless } from "../components/Notice";
export { useToast } from "../components/Toast";
export { Icon } from "../components/Icon";
export type { MenuItem } from "../components/primitives";

// the phone
export { usePageLayout } from "../mobile/layout";
export { NO_ACTION, useAppBar } from "../mobile/appbar";
export { useProjectBar } from "../mobile/projectBar";
export { FormActions, StepBar, type StepState } from "../mobile/flow";
export { ProposalSheet, RowSheet, useRowSheets } from "../mobile/RowSheets";

// lists of rules
export { ConflictNotice } from "../components/automations/ConflictNotice";
export { DeleteConfirm, ProposalButtons, SwitchOnConfirm, useSwitchOn } from "../components/automations/RuleButtons";
export { useConflictFail, useRuleList } from "../components/automations/useRuleList";

// a line in the chat; the person sends it
export { useAssistant } from "../api/assistant";
export { useAskInChat } from "../components/bubbles/queries";

// the shapes of core's own routes (generated from the contracts): each plugin adds what its road answers
export type {
  AutomationAction, AutomationErrorItem, AutomationFilters, AutomationLayoutOut, AutomationLayoutPoint, AutomationLayoutResponse, AutomationMoment, AutomationOut,
  AutomationRecoveryResponse, AutomationResponse, AutomationSchema, AutomationSchemaResponse, AutomationSettings, AutomationSettingsResponse, AutomationStatus,
  AutomationWhen, AutomationsResponse, CloseThreadRequest, Erased, OpenThreadRequest, ReadThreadRequest, SearchThreadsRequest, SearchThreadsResponse, ThreadMessageOut, ThreadMessagesResponse, ThreadOut, ThreadResponse, ThreadsResponse, WriteThreadRequest, CreateAutomationRequest, DismissMissedAutomationRequest, MissedAutomationOut, PreviewOut, ProjectDraftsOut, ProjectOut,
  ProjectRuleDraftsResponse, ProposalDecisionRequest, PutAutomationRequest, PutAutomationSettingsRequest, ScheduleSpec, ScheduledProduce, ScheduledRunOut,
  ScheduledRunsResponse, ScheduledTaskBody, ScheduledTaskOut, ScheduledTaskResponse, ScheduledTasksResponse, ValidateAutomationRequest, ValidateAutomationResponse,
} from "../api/types";
export { STATUSES } from "../api/types";
