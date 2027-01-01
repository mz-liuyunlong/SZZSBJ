import AdGroupItems from "./tabs/AdGroupItems";
import { Tabs } from "antd";
import PageShell from "@/components/page/PageShell";
import type { NavigationPage } from "@/config/navigation";
import DeliveryManagementTab from "@/pages/ads/campaigns/tabs/DeliveryManagementTab";
import "@/pages/ads/campaigns/AdsCampaignsPage.css";

interface AdsCampaignsPageProps {
  page: NavigationPage;
}

function AdsCampaignsPage({ page }: AdsCampaignsPageProps) {
  return (
    <PageShell page={page}>
      <div className="ads-campaigns-page">
        <Tabs
          className="ads-campaigns-page__main-tabs"
          activeKey="delivery"
          items={[
            {
              key: "delivery",
              label: "投放管理",
              children: (
                <Tabs
                  destroyOnHidden
                  items={[
                    {
                      key: "campaigns",
                      label: "广告活动（演示）",
                      children: <DeliveryManagementTab />,
                    },
                    {
                      key: "groups",
                      label: "广告组",
                      children: <AdGroupItems />,
                    },
                  ]}
                />
              ),
            },
          ]}
        />
      </div>
    </PageShell>
  );
}

export default AdsCampaignsPage;
