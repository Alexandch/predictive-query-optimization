cask "predictive-query-optimization" do
  version "1.0.0"
  sha256 "c6c55ff4960c97b297b5deb72c1d4d76251a6ac4f65dc8fc43f557253e2de46c"

  url "https://github.com/Alexandch/predictive-query-optimization/releases/download/v#{version}/PredictiveQueryOptimization-#{version}-macOS-arm64.zip"
  name "Predictive Query Optimization"
  desc "Compare query rewrites and indexes on PostgreSQL test databases"
  homepage "https://alexandch.github.io/predictive-query-optimization/"

  depends_on arch: :arm64

  app "PredictiveQueryOptimization.app"
end
