export default function LoadingState() {
  return (
    <div className="loading" role="status" aria-label="Loading">
      <div className="skeleton w-40" />
      <div className="skeleton w-100" />
      <div className="skeleton w-70" />
    </div>
  );
}
