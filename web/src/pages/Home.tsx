import { SEO, OrganizationSchema, ProductSchema } from '@/components/SEO';
import { Hero } from '@/components/sections/Hero';
import { TrustBar } from '@/components/sections/TrustBar';
import { FeatureDemandCloud } from '@/components/sections/FeatureDemandCloud';
import { ProblemSolution } from '@/components/sections/ProblemSolution';
import { BentoFeatures } from '@/components/sections/BentoFeatures';
import { EdgeAdvantage } from '@/components/sections/EdgeAdvantage';
import { DashboardPreview } from '@/components/sections/DashboardPreview';
import { ComparisonTable } from '@/components/sections/ComparisonTable';
import { Testimonials } from '@/components/sections/Testimonials';
import { CtaBlock } from '@/components/sections/CtaBlock';

export function Home() {
  return (
    <>
      <SEO path="/" />
      <OrganizationSchema />
      <ProductSchema />
      <Hero />
      <TrustBar />
      <FeatureDemandCloud />
      <ProblemSolution />
      <BentoFeatures />
      <EdgeAdvantage />
      <DashboardPreview />
      <ComparisonTable />
      <Testimonials />
      <CtaBlock />
    </>
  );
}
