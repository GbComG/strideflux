export default function BrandMark({ size = 32 }: { size?: number }) {
  return (
    <img src="/assets/brand/strideflux.png" alt="" width={size} height={size}
      className="block shrink-0 rounded-[9px]" />
  );
}
