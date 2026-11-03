{{/* Fixed resource names (deploy/CONTRACT.md): independent of the release name. */}}
{{- define "bw.dbSecret" -}}breakwater-db{{- end -}}
{{- define "bw.s3Secret" -}}breakwater-s3{{- end -}}

{{- define "bw.chart" -}}
{{ .Chart.Name }}-{{ .Chart.Version | replace "+" "_" }}
{{- end -}}

{{/* Labels shared by every object. */}}
{{- define "bw.labels" -}}
app.kubernetes.io/name: breakwater
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/part-of: breakwater
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
helm.sh/chart: {{ include "bw.chart" . }}
{{- with .Values.commonLabels }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/* Selector labels for one component: (dict "component" "api") */}}
{{- define "bw.selector" -}}
app.kubernetes.io/name: breakwater
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "bw.image" -}}
{{ .Values.image.repository }}:{{ .Values.image.tag }}
{{- end -}}

{{- define "bw.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{ .Values.serviceAccount.name }}
{{- else -}}
{{ default "default" .Values.serviceAccount.name }}
{{- end -}}
{{- end -}}

{{/* DSN: explicit value, else the bundled Postgres, else "" (external Secret). */}}
{{- define "bw.dsn" -}}
{{- if .Values.db.dsn -}}
{{ .Values.db.dsn }}
{{- else if .Values.postgres.enabled -}}
postgresql://{{ .Values.postgres.username }}:{{ .Values.postgres.password }}@breakwater-postgres.{{ .Release.Namespace }}.svc:5432/{{ .Values.postgres.database }}?sslmode=disable
{{- end -}}
{{- end -}}

{{- define "bw.s3Endpoint" -}}
{{- if .Values.minio.enabled -}}
http://breakwater-minio.{{ .Release.Namespace }}.svc:9000
{{- else -}}
{{ .Values.artifacts.s3.endpoint }}
{{- end -}}
{{- end -}}

{{/* True when static S3 credentials are configured (MinIO or explicit keys). */}}
{{- define "bw.s3HasCreds" -}}
{{- if or .Values.minio.enabled .Values.artifacts.s3.accessKey -}}true{{- end -}}
{{- end -}}

{{/* Pod annotations shared by api/worker/job pods: roll on secret/image change. */}}
{{- define "bw.podAnnotations" -}}
checksum/db: {{ include "bw.dsnChecksum" . }}
{{- with .Values.image.id }}
breakwater.io/image-id: {{ . | quote }}
{{- end }}
{{- end -}}

{{- define "bw.dsnChecksum" -}}
{{- with include "bw.dsn" . -}}
{{ . | sha256sum | trunc 16 }}
{{- else -}}
external
{{- end -}}
{{- end -}}

{{/*
Environment shared by every Breakwater container (api, worker, schema job).
Call with (dict "ctx" $ "service" "breakwater-api").
*/}}
{{- define "bw.env" -}}
{{- $ := .ctx -}}
{{- $c := $.Values.config -}}
- name: BW_DSN
  valueFrom:
    secretKeyRef: {name: {{ include "bw.dbSecret" $ }}, key: dsn}
- name: BW_ARTIFACTS
  value: {{ $.Values.artifacts.url | quote }}
- name: BW_S3_ENDPOINT
  value: {{ include "bw.s3Endpoint" $ | quote }}
{{- if include "bw.s3HasCreds" $ }}
- name: BW_S3_KEY
  valueFrom:
    secretKeyRef: {name: {{ include "bw.s3Secret" $ }}, key: accessKey}
- name: BW_S3_SECRET
  valueFrom:
    secretKeyRef: {name: {{ include "bw.s3Secret" $ }}, key: secretKey}
{{- else }}
# empty = boto3 default credential chain (IRSA)
- name: BW_S3_KEY
  value: ""
- name: BW_S3_SECRET
  value: ""
{{- end }}
- name: BW_EXECUTOR
  value: {{ $c.executor | quote }}
- name: BW_WORKER_CONCURRENCY
  value: {{ $c.workerConcurrency | quote }}
- name: BW_LEASE_SECONDS
  value: {{ $c.leaseSeconds | quote }}
- name: BW_HEARTBEAT_SECONDS
  value: {{ $c.heartbeatSeconds | quote }}
- name: BW_REAPER_INTERVAL
  value: {{ $c.reaperInterval | quote }}
- name: BW_METRICS_PORT
  value: {{ $c.metricsPort | quote }}
- name: BW_API_HOST
  value: "0.0.0.0"
- name: BW_API_PORT
  value: {{ $.Values.api.port | quote }}
- name: BW_TRACING
  value: {{ if $c.tracing }}"1"{{ else }}"0"{{ end }}
- name: OTEL_EXPORTER_OTLP_ENDPOINT
  value: {{ $c.otlpEndpoint | quote }}
- name: OTEL_SERVICE_NAME
  value: {{ .service | quote }}
- name: POD_NAME
  valueFrom:
    fieldRef: {fieldPath: metadata.name}
- name: POD_NAMESPACE
  valueFrom:
    fieldRef: {fieldPath: metadata.namespace}
- name: NODE_NAME
  valueFrom:
    fieldRef: {fieldPath: spec.nodeName}
- name: OTEL_RESOURCE_ATTRIBUTES
  value: "k8s.pod.name=$(POD_NAME),k8s.namespace.name=$(POD_NAMESPACE),k8s.node.name=$(NODE_NAME)"
{{- with $c.extraEnv }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/* Init container that waits until the schema exists. (dict "ctx" $) */}}
{{- define "bw.waitForSchema" -}}
{{- $ := .ctx -}}
- name: wait-for-schema
  image: {{ include "bw.image" $ }}
  imagePullPolicy: {{ $.Values.image.pullPolicy }}
  securityContext:
    {{- toYaml $.Values.securityContext | nindent 4 }}
  env:
    - name: BW_DSN
      valueFrom:
        secretKeyRef: {name: {{ include "bw.dbSecret" $ }}, key: dsn}
    - name: BW_WAIT_SECONDS
      value: {{ $.Values.waitForSchema.timeoutSeconds | quote }}
  command:
    - python
    - -c
    - |
      import asyncio, os, sys, time
      import asyncpg
      async def main():
          deadline = time.monotonic() + float(os.environ["BW_WAIT_SECONDS"])
          while True:
              try:
                  conn = await asyncpg.connect(os.environ["BW_DSN"], timeout=3)
                  try:
                      ok = await conn.fetchval(
                          "SELECT to_regclass('trials') IS NOT NULL"
                          " AND to_regclass('results') IS NOT NULL"
                          " AND to_regclass('workers') IS NOT NULL")
                  finally:
                      await conn.close()
                  if ok:
                      print("schema present", flush=True)
                      return 0
                  print("waiting: schema not applied yet", flush=True)
              except Exception as e:
                  print(f"waiting: {type(e).__name__}: {e}", flush=True)
              if time.monotonic() > deadline:
                  print("gave up waiting for the schema", flush=True)
                  return 1
              await asyncio.sleep(2)
      sys.exit(asyncio.run(main()))
  resources:
    {{- toYaml $.Values.waitForSchema.resources | nindent 4 }}
{{- end -}}

{{/* Tolerations that bound how long pods stay on a failed node. (seconds) */}}
{{- define "bw.nodeFailureTolerations" -}}
- key: node.kubernetes.io/unreachable
  operator: Exists
  effect: NoExecute
  tolerationSeconds: {{ . }}
- key: node.kubernetes.io/not-ready
  operator: Exists
  effect: NoExecute
  tolerationSeconds: {{ . }}
{{- end -}}
