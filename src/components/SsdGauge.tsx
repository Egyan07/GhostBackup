interface SsdGaugeProps {
  used?: number;
  total?: number;
}

/**
 * SSD capacity as a measured rule, not a ring: the used span against the whole,
 * with the 85% mark drawn so the threshold is visible before it is crossed.
 */
export default function SsdGauge({ used = 0, total = 100 }: SsdGaugeProps) {
  const pct = total > 0 ? Math.min((used / total) * 100, 100) : 0;
  const tone = pct > 85 ? "bad" : pct > 65 ? "warn" : "";

  return (
    <div className="capacity">
      <div className="capacity-value">
        <span className="mono">{pct.toFixed(0)}%</span>
        <span className="unit">of {total} GB used</span>
      </div>
      <div
        className="capacity-bar"
        role="meter"
        aria-valuenow={Math.round(pct)}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-label="SSD capacity used"
      >
        <div className={`capacity-fill ${tone}`} style={{ width: `${pct}%` }} />
        <div className="capacity-mark" style={{ left: "85%" }} />
      </div>
    </div>
  );
}
