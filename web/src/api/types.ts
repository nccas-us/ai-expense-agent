// Response shapes of the API (docs/API_SPEC.md). Hand-written and deliberately partial: only
// the fields the UI reads. The server stays the source of truth for every rule.

export type Role = "EMPLOYEE" | "APPROVER" | "FINANCE" | "ADMIN" | "AUDITOR";

export interface Me {
  user_id: string;
  organization_id: string;
  organization_name: string | null;
  roles: Role[];
  // Null for development tokens, which have no user record.
  email: string | null;
  display_name: string | null;
  has_password: boolean;
  identities: string[];
  auth: "SESSION" | "DEV_TOKEN";
}

export interface SignInProvider {
  name: string;
  label: string;
  accepts_invitations: boolean;
}

export interface AuthConfig {
  password: boolean;
  providers: SignInProvider[];
  dev_tokens: boolean;
}

export interface LinkDetails {
  purpose: "INVITE" | "PASSWORD_RESET";
  email: string;
  display_name: string;
  organization_name: string;
  expires_at: string;
}

export type UserStatus = "INVITED" | "ACTIVE" | "DISABLED";

export interface UserRecord {
  user_id: string;
  email: string;
  display_name: string;
  roles: Role[];
  status: UserStatus;
  has_password: boolean;
  identities: string[];
  last_sign_in_at: string | null;
  created_at: string;
}

export interface IssuedLink {
  user: UserRecord;
  link: { purpose: "INVITE" | "PASSWORD_RESET"; url: string; expires_at: string };
}

export interface MoneyValue {
  amount: string;
  currency: string;
}

export interface ReceiptUpload {
  receipt_id: string;
  processing_job_id: string;
  status: string;
  exact_duplicate_detected: boolean;
}

export interface Receipt {
  receipt_id: string;
  content_type: string;
  processing: { status: string; last_error_code: string | null };
  expense_draft_id: string | null;
}

export interface Extraction {
  merchant: string | null;
  transaction_date: string | null;
  total: MoneyValue | null;
  receipt_number: string | null;
  confidence: Record<string, number>;
  provider: string;
  model: string;
}

export interface Issue {
  code: string;
  field: string | null;
  details: Record<string, unknown>;
}

export type ClaimStatus =
  | "DRAFT"
  | "PENDING_APPROVAL"
  | "NEEDS_INFO"
  | "APPROVED"
  | "REJECTED"
  | "EXPORT_PENDING"
  | "EXPORTED"
  | "EXPORT_FAILED";

export interface Draft {
  draft_id: string;
  receipt_id: string;
  employee_user_id: string;
  status: "NEEDS_INFO" | "READY";
  version: number;
  merchant: string | null;
  transaction_date: string | null;
  amount: MoneyValue | null;
  category_id: string | null;
  category_source: "MERCHANT_MAPPING" | "AI" | "EMPLOYEE" | null;
  business_purpose: string | null;
  project_code: string | null;
  client_name: string | null;
  field_sources: Record<string, "EXTRACTION" | "EMPLOYEE">;
  issues: Issue[];
  category_recommendation: {
    category_id: string | null;
    confidence: number | null;
    rationale: string | null;
    applied: boolean;
  } | null;
  claim_id: string | null;
  claim_status: ClaimStatus | null;
  created_at: string;
}

export interface Category {
  category_id: string;
  code: string;
  name: string;
  description: string | null;
  active: boolean;
  external_mapping: Record<string, Record<string, string>>;
}

export interface RuleResult {
  rule_id: string;
  rule_code: string;
  rule_type: string;
  result: "PASS" | "WARN" | "FAIL";
  reason_code: string;
  message: string;
  approval_level: string | null;
}

export interface DuplicateFinding {
  candidate_draft_id: string | null;
  strength: "DEFINITIVE" | "HIGH" | "MEDIUM";
  signals: string[];
  day_difference: number | null;
}

export interface Assessment {
  assessment_id: string;
  draft_version: number;
  stale: boolean;
  decision: "AUTO_PROCESS" | "REVIEW" | "REJECT_RECOMMENDATION";
  reason_codes: string[];
  required_approvals: string[];
  policy: {
    name: string | null;
    version: number | null;
    status: "PASS" | "WARN" | "FAIL";
    results: RuleResult[];
  } | null;
  duplicates: DuplicateFinding[];
  created_at: string;
}

export interface ApprovalAction {
  action: "APPROVE" | "REJECT" | "REQUEST_INFO";
  actor_user_id: string;
  reason_code: string | null;
  comment: string | null;
  created_at: string;
}

export interface ApprovalStep {
  approval_request_id: string;
  submission_number: number;
  sequence: number;
  level: "MANAGER" | "FINANCE";
  approver_user_id: string | null;
  approver_role: string | null;
  status: "PENDING" | "APPROVED" | "REJECTED" | "INFO_REQUESTED" | "CANCELLED";
  created_at: string;
  actions: ApprovalAction[];
}

export interface MailingAddress {
  line1: string;
  line2: string | null;
  city: string;
  state: string;
  postal_code: string;
}

export interface Reimbursement {
  method: "ZELLE" | "CHECK" | null;
  zelle_account: string | null;
  check_payable_to: string | null;
  check_address: MailingAddress | null;
  /** False for approvers and auditors: they see the method only. */
  details_visible: boolean;
}

export interface ClaimItem {
  draft_id: string;
  receipt_id: string;
  position: number;
  merchant: string | null;
  transaction_date: string | null;
  amount: MoneyValue | null;
  category_id: string | null;
  business_purpose: string | null;
  project_code: string | null;
  client_name: string | null;
  draft_status: "NEEDS_INFO" | "READY";
  decision: string | null;
  reason_codes: string[];
  assessment_id: string | null;
}

/** An expense report (the API calls it a claim). */
export interface Claim {
  claim_id: string;
  employee_user_id: string;
  title: string;
  status: ClaimStatus;
  submission_number: number;
  reimbursement: Reimbursement;
  total: MoneyValue | null;
  item_count: number;
  decision: string | null;
  approval_plan: string[];
  items: ClaimItem[];
  approvals: ApprovalStep[] | null;
  export: {
    export_job_id: string;
    status: string;
    external_reference: string | null;
    last_error_code: string | null;
  } | null;
  submitted_at: string | null;
  decided_at: string | null;
  created_at: string;
}

export interface InboxItem {
  approval_request_id: string;
  claim_id: string;
  level: "MANAGER" | "FINANCE";
  requested_at: string;
  employee_user_id: string;
  title: string;
  total: MoneyValue | null;
  item_count: number;
  decision: string | null;
}

export interface PolicySet {
  policy_set_id: string;
  name: string;
  version: number;
  description: string | null;
  status: "DRAFT" | "ACTIVE" | "RETIRED";
  rule_count: number;
  created_at: string;
  rules: { rule_code: string; rule_type: string; configuration: Record<string, unknown> }[] | null;
}

export interface ApproverAssignment {
  employee_user_id: string;
  approver_user_id: string;
  updated_at: string;
  reassigned_request_count: number;
}
