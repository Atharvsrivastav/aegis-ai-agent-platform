import type { Metadata } from "next";
import { ErrorBanner } from "@/components/feedback/states";
import { PageHeader } from "@/components/layout/page-header";
import { AlertsConsoleClient } from "@/features/alerts/alerts-console-client";
import {
  getAlertEvents,
  getAlertRules,
  getWebhookDeliveries,
} from "@/lib/api/alerts.api";
import { requireOperatorSession } from "@/lib/auth/session";

export const metadata: Metadata = {
  title: "Alerts & Budgets",
};

export default async function AlertsPage() {
  const session = await requireOperatorSession();

  const dataRes = await Promise.all([
    getAlertRules(),
    getAlertEvents(),
    getWebhookDeliveries(),
  ]).catch((err: unknown) =>
    err instanceof Error ? err : new Error("Unable to load alerting data."),
  );

  if (dataRes instanceof Error) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Alerts & Budgets"
          description="Monitor cost budgets, error rates, evaluation regressions, and stale workers."
        />
        <ErrorBanner detail={dataRes.message} />
      </div>
    );
  }

  const [rules, events, deliveries] = dataRes;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Alerts & Budgets"
        description="Monitor cost budgets, error rates, evaluation regressions, and stale workers."
      />
      <AlertsConsoleClient
        initialRules={rules.items}
        initialEvents={events.items}
        initialDeliveries={deliveries.items}
        permissions={session.permissions}
      />
    </div>
  );
}
