cask "predictive-query-optimization" do
  version "1.1.0"
  sha256 "f99fedf5dba46467d085828a1f750674926c2fa01ebaf70ec82db18a3a026d66"

  url "https://github.com/Alexandch/predictive-query-optimization/releases/download/v#{version}/PredictiveQueryOptimization-#{version}-macOS-arm64.zip"
  name "Predictive Query Optimization"
  desc "Compare query rewrites and indexes on PostgreSQL test databases"
  homepage "https://alexandch.github.io/predictive-query-optimization/"

  depends_on arch: :arm64

  app "PredictiveQueryOptimization.app"
end
