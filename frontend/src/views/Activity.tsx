import { Ledger } from "../components/Ledger";
import { Page } from "../components/ui";

export default function Activity() {
  return (
    <Page crumbs={[{ label: "Overview", to: "/" }, { label: "Activity" }]} eyebrow="Ledger" title="Activity"
      lede="Every bank and card transaction. Filters live in the address bar, so any view can link straight here.">
      <Ledger mode="page" />
    </Page>
  );
}
