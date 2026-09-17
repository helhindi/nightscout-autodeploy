# CamAPS companion Lambda (OpenTofu)

Polls CamDiab Cognito from eu-west-2 (London) every minute and POSTs any
glucose it finds to Nightscout. Clinic Glooko on IONOS is unchanged.

Secrets stay in AWS Secrets Manager. They are not in git.

## First apply (local)

Creates the GitHub OIDC deploy role that CI assumes. Until this has run once,
PR plan cannot assume `github-actions-nightscout-autodeploy`.

```bash
./scripts/package-companion-lambda.sh
cd infra/companion-lambda
tofu init
tofu apply
```

Then load secrets (not in git):

```bash
aws secretsmanager put-secret-value \
  --region eu-west-2 \
  --secret-id nightscout/camaps-companion \
  --secret-string '{"companion_password":"...","nightscout_api_secret":"..."}'
```

GitHub Actions assumes
`arn:aws:iam::765337712210:role/github-actions-nightscout-autodeploy` (OIDC).
Plan on pull requests; apply on merge to main.

CamDiab WAF blocked the US IONOS IP. London Lambda may still fail if the WAF
blocks all AWS/hosting ASNs. One InitiateAuth from eu-west-2 is the test;
do not keep retrying from a blocked IP.
