import type { DeliveryAddress } from "../api";
import { t } from "../i18n";
import "../i18n/review";
import { UncertainBadge } from "./Uncertainty";

// Inquiry-level delivery address (extraction contract v4): the verbatim
// text is the source of truth; street/PLZ/Ort/Land are shown only where
// the deterministic split succeeded — never guessed.

const LAND_CODES = ["AT", "DE", "CH", "LI"];

function landLabel(code: string): string {
  return LAND_CODES.includes(code) ? t(`review.land.${code}`) : code;
}

export default function DeliveryAddressCard({
  address,
}: {
  address: DeliveryAddress | null | undefined;
}) {
  if (!address) return null;
  const rows: [string, string | null][] = [
    [t("review.address.zusatz"), address.zusatz],
    [t("review.address.strasse"), address.strasse],
    [t("review.address.plzOrt"), address.plz ? `${address.plz} ${address.ort ?? ""}` : null],
    [t("review.address.land"), address.land ? landLabel(address.land) : null],
  ];
  return (
    <section className="bg-white rounded-xl shadow p-4"
             data-testid="delivery-address">
      <h3 className="font-medium mb-2">
        {t("review.deliveryAddress")}
        {address.unsicher && <UncertainBadge conf={address.confidence} />}
      </h3>
      <p className="text-sm text-slate-700 whitespace-pre-wrap">
        „{address.text}"
      </p>
      {address.parsed ? (
        <dl className="mt-2 grid grid-cols-[8rem_1fr] gap-x-3 gap-y-0.5
                       text-sm">
          {rows.map(([label, value]) => (
            <div key={label} className="contents">
              <dt className="text-slate-400">{label}</dt>
              <dd className="text-slate-700">{value ?? "—"}</dd>
            </div>
          ))}
        </dl>
      ) : (
        <p className="mt-2 text-xs text-amber-800">
          {t("review.addressUnparsed")}
        </p>
      )}
    </section>
  );
}
