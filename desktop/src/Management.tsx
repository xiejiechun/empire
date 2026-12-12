import Resources from "./Resources";
import { useEffect, useRef, useState } from "react";
import {
  Alert,
  App,
  Button,
  Descriptions,
  Drawer,
  Form,
  Input,
  InputNumber,
  Modal,
  Pagination,
  Select,
  Space,
  Table,
  Tag,
} from "antd";
import { command, Data, time, useQuery } from "./api";
import { Details, ObjectTable, QueryNotice } from "./shared";
const titles: Record<string, string> = {
  sites: "站点访问规则",
  exits: "采集出口",
  resources: "共享下载资源",
  identities: "身份管理",
  health: "运行状态",
};
export default function Management({
  page,
  onNavigate,
}: {
  page: string;
  onNavigate?: (page: string) => void;
}) {
  return (
    <div className="page-stack">
      <div className="page-heading-v2">
        <h1>{titles[page]}</h1>
        {page === "exits" && (
          <Button onClick={() => onNavigate?.("sites")}>站点访问规则</Button>
        )}
      </div>
      <section className="workspace-surface fill manager">
        {page === "sites" ? (
          <Sites />
        ) : page === "resources" ? (
          <Resources />
        ) : page === "identities" ? (
          <Identities />
        ) : page === "exits" ? (
          <Exits />
        ) : (
          <Health />
        )}
      </section>
    </div>
  );
}
function Health() {
  const q = useQuery("health.read", {}, 3000);
  return (
    <>
      <QueryNotice query={q} />
      <p>{q.data?.status || q.data?.error}</p>
      <ObjectTable rows={q.data?.plugins || []} />
    </>
  );
}
function Exits() {
  const q = useQuery("exits.read", {}, 5000);
  const rows = q.data?.devices || [];
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [form] = Form.useForm();
  const { message } = App.useApp();
  const unavailable: Data[] = q.data?.unavailable || [];
  const configured: string[] = q.data?.configured_centers || [];
  const centers = [...new Set<string>([...configured, ...[...rows, ...unavailable].map((r: Data) => r.center).filter(Boolean)])].sort();
  const ips = [...new Set<string>(rows.map((r: Data) => r.exit_ip || r.code))];
  return (
    <>
      <QueryNotice query={q} />
      <Space>
        <Tag>在线设备 {q.data?.online ?? "未知"}</Tag>
        <Tag>调度出口 {q.data?.online_egresses ?? "未知"}</Tag>
        <Tag>等待分配 {q.data?.waiting ?? "未知"}</Tag>
        <Button onClick={q.refresh}>刷新</Button>
        <Button onClick={() => {
          form.resetFields();
          if (centers.length === 1) form.setFieldValue("center", centers[0]);
          setEditing(true);
        }}>管理共享密钥</Button>
      </Space>
      <Modal open={editing} title="管理中心共享密钥" okText="保存" cancelText="取消"
        confirmLoading={saving} closable={!saving} maskClosable={!saving}
        onCancel={() => { if (!saving) { form.resetFields(); setEditing(false); } }}
        onOk={() => form.submit()}>
        <Form form={form} layout="vertical" disabled={saving} onFinish={async (values) => {
          setSaving(true);
          try {
            await command("exits.key.save", values);
            form.resetFields();
            setEditing(false);
            q.refresh();
          } catch { message.error("共享密钥保存失败，请重试"); }
          finally { setSaving(false); }
        }}>
          <Form.Item name="center" label="中心" rules={[{required: true}]}>
            <Select options={centers.map(value => ({value, label: value + (configured.includes(value) ? "（已配置）" : "（待配置）")}))} />
          </Form.Item>
          <Form.Item name="key_hex" label="新共享密钥" extra="保存后，新建代理连接使用新密钥。"
            rules={[{required: true}, {pattern: /^[0-9a-fA-F]{64}$/, message: "请输入 64 个十六进制字符"}]}>
            <Input.Password autoComplete="new-password" visibilityToggle={false} />
          </Form.Item>
        </Form>
      </Modal>
      {unavailable.length > 0 && <details><summary>未参与调度的节点（{unavailable.length}）</summary>
        <Table rowKey="code" size="small" dataSource={unavailable} pagination={{pageSize: 10}}
          columns={[{title: "设备编号", dataIndex: "code"}, {title: "中心", dataIndex: "center"},
                    {title: "原因", dataIndex: "reason"}]} />
      </details>}
      {q.data?.error && <Alert type="warning" title={q.data.error} />}
      <Table
        rowKey="ip"
        dataSource={ips.map((ip) => ({
          ip,
          devices: rows.filter((r: Data) => (r.exit_ip || r.code) === ip),
        }))}
        pagination={{ pageSize: 20 }}
        expandable={{
          expandedRowRender: (r) => <ObjectTable rows={r.devices} />,
        }}
        columns={[
          { title: "出口 IP / 设备编号", dataIndex: "ip" },
          { title: "设备数量", render: (_, r) => r.devices.length },
          {
            title: "当前占用",
            render: (_, r) =>
              r.devices.reduce(
                (n: number, d: Data) => n + Number(d.busy || 0),
                0,
              ),
          },
          {
            title: "请求次数",
            render: (_, r) =>
              r.devices.reduce(
                (n: number, d: Data) => n + Number(d.requests || 0),
                0,
              ),
          },
        ]}
      />
      <p className="muted">
        同IP设备共用出口许可；不同站点独立分配。不展示代理凭据、不主动探测节点。
      </p>
    </>
  );
}
function Sites() {
  const [offset, setOffset] = useState(0),
    [editing, setEditing] = useState<Data>(),
    [busy, setBusy] = useState(false);
  const q = useQuery("sites.list", { offset, limit: 25 }, 5000);
  const [form] = Form.useForm();
  const { message } = App.useApp();
  const mode = Form.useWatch("scaling_mode", form);
  const fields = [
    ["proxy_interval_ms", "每出口 IP 间隔（毫秒）", 100, 60000],
    ["min_interval_ms", "本机直连间隔（毫秒）", 100, 60000],
    ["total_interval_ms", "固定全站间隔（毫秒）", 100, 60000],
    ["max_concurrency", "并发安全阀（0 跟随全局）", 0, 4096],
    ["max_rps", "全站每秒保护（0 不额外限制）", 0, 100],
  ];
  return (
    <>
      <QueryNotice query={q} />
      <Table<Data>
        rowKey="name"
        scroll={{ x: 1050 }}
        pagination={false}
        dataSource={q.data?.sites || []}
        columns={[
          { title: "站点", dataIndex: "name" },
          { title: "共享任务数", dataIndex: "task_count" },
          {
            title: "最近 10 秒请求数",
            dataIndex: "recent_rps",
            render: (v) => typeof v === "number" && Number.isFinite(v)
              ? Math.round(v * 10) : "未知",
          },
          {
            title: "当前并发请求数",
            dataIndex: "active_requests",
            render: (v) => v ?? "未知",
          },
          {
            title: "模式",
            dataIndex: "scaling_mode",
            render: (v) => (v === "auto" ? "按出口自动扩展" : "固定限速"),
          },
          { title: "每出口间隔 ms", dataIndex: "proxy_interval_ms" },
          {
            title: "并发上限",
            dataIndex: "max_concurrency",
            render: (v) => (v === 0 ? "跟随全局" : v),
          },
          {
            title: "",
            render: (_, r) => (
              <Button
                onClick={() => {
                  setEditing(r);
                  form.setFieldsValue(
                    Object.fromEntries(
                      ["scaling_mode", ...fields.map((f) => String(f[0]))].map(
                        (key) => [key, r[key]],
                      ),
                    ),
                  );
                }}
              >
                编辑规则
              </Button>
            ),
          },
        ]}
        expandable={{ expandedRowRender: (r) => <Details value={r} /> }}
      />
      <p className="muted">
        每 5 秒刷新。最近 10 秒请求数为该站点所有任务实际发起的请求总数（含重试）；当前并发请求数为此刻在途请求数。无请求时显示 0，读取失败时以上方过期提示为准。
      </p>
      <Pagination
        current={offset / 25 + 1}
        pageSize={25}
        showSizeChanger={false}
        total={q.data?.total || 0}
        onChange={(v) => setOffset((v - 1) * 25)}
      />
      <Drawer
        open={!!editing}
        size={480}
        title={`${editing?.name} · 访问规则`}
        onClose={() => setEditing(undefined)}
        footer={
          <Button
            type="primary"
            loading={busy}
            onClick={async () => {
              try {
                const values = await form.validateFields();
                setBusy(true);
                await command("sites.save", { name: editing?.name, values });
                message.success("站点规则已保存");
                setEditing(undefined);
              } catch (e) {
                message.error(String(e));
              } finally {
                setBusy(false);
              }
            }}
          >
            保存规则
          </Button>
        }
      >
        <Alert type="info" title="同站点任务共享；保存不解除429冷却" />
        <Form form={form} layout="vertical">
          <Form.Item
            name="scaling_mode"
            label="速度模式"
            rules={[{ required: true }]}
          >
            <Select
              options={[
                { value: "auto", label: "按健康独立出口自动扩展" },
                { value: "fixed", label: "固定限速" },
              ]}
            />
          </Form.Item>
          {fields.map(([key, label, min, max]) => (
            <Form.Item
              key={key}
              name={String(key)}
              label={String(label)}
              hidden={key === "total_interval_ms" && mode !== "fixed"}
              rules={[{ required: true }]}
            >
              <InputNumber
                min={Number(min)}
                max={Number(max)}
                precision={0}
                changeOnWheel={false}
              />
            </Form.Item>
          ))}
        </Form>
      </Drawer>
    </>
  );
}
function Identities() {
  const catalog = useQuery("identities.catalog", {}, 30000);
  const [platform, setPlatform] = useState(""),
    [offset, setOffset] = useState(0),
    [node, setNode] = useState<Data>();
  useEffect(() => {
    if (!platform && catalog.data?.length) setPlatform(catalog.data[0].id);
  }, [catalog.data]);
  const q = useQuery(
    "identities.read",
    { platform, offset, limit: 25 },
    10000,
    !!platform,
  );
  const selected = q.data?.rows?.find((row: Data) => row.code === node?.code);
  const { message } = App.useApp();
  return (
    <>
      <QueryNotice query={catalog} />
      <Space>
        <Select
          style={{ width: 220 }}
          value={platform || undefined}
          placeholder="选择平台"
          onChange={(v) => {
            setPlatform(v);
            setOffset(0);
            setNode(undefined);
          }}
          options={(catalog.data || []).map((r: Data) => ({
            value: r.id,
            label: r.name,
          }))}
        />
        <Button onClick={q.refresh}>刷新状态</Button>
        <Tag>协议 {q.data?.protocol_version ?? "未知"}</Tag>
        <Button
          disabled={!q.data || !!q.error}
          onClick={() =>
            Modal.confirm({
              title: `${q.data.running ? "停止" : "启动"}平台身份服务？`,
              content: "影响平台所有共享任务；读取页面不会自行申请或登录。",
              okText: "确认执行",
              cancelText: "取消",
              onOk: async () => {
                try {
                  await command("identity.service", {
                    platform,
                    action: q.data.running ? "stop" : "start",
                  });
                } catch (e) {
                  message.error(String(e));
                  throw e;
                }
              },
            })
          }
        >
          {q.data?.running ? "停止自动身份服务" : "启动自动身份服务"}
        </Button>
      </Space>
      <QueryNotice query={q} />
      {q.data?.warning && <Alert type="warning" title={q.data.warning} />}
      <Descriptions
        size="small"
        items={[
          {
            key: "total",
            label: "保留档案",
            children: q.data?.profile_count ?? "未知",
          },
          {
            key: "directory",
            label: "目录在线设备",
            children: q.data?.online_count ?? "未知",
          },
          {
            key: "current",
            label: "当前操作",
            children: q.data?.current?.length ?? "未知",
          },
          {
            key: "last",
            label: "上一已结束操作",
            children: q.data?.last_run
              ? `${q.data.last_run.status} · ${time(q.data.last_run.finished_at)}`
              : "无保留记录",
          },
        ]}
      />
      <Table<Data>
        rowKey="code"
        dataSource={q.data?.rows || []}
        pagination={false}
        columns={[
          { title: "固定节点", dataIndex: "code" },
          {
            title: "目录",
            dataIndex: "directory_status",
            render: (v: string) => ({
              online: "在线",
              cooling: "在线 · 连接冷却中",
              local: "本机直连",
              offline: "离线，档案保留",
              unknown: "目录状态未知",
            }[v] ?? "目录状态未知"),
          },
          { title: "申请状态", dataIndex: "registration" },
          {
            title: "上一操作",
            render: (_, r) => r.last_run?.status || "无保留记录",
          },
          { title: "当前操作", render: (_, r) => r.current?.length || 0 },
          {
            title: "",
            render: (_, r) => (
              <Button onClick={() => setNode(r)}>参数与诊断</Button>
            ),
          },
        ]}
      />
      <Pagination
        current={offset / 25 + 1}
        pageSize={25}
        showSizeChanger={false}
        total={q.data?.total || 0}
        onChange={(v) => setOffset((v - 1) * 25)}
      />
      <Drawer
        open={!!node}
        title={`${node?.code} · 身份详情`}
        size={600}
        onClose={() => setNode(undefined)}
      >
        {platform === "ths-yuanhang" && selected?.registration === "unknown" && (
          selected.recovery_at ? <Alert type="warning" title={`已于 ${time(selected.recovery_at)} 重试过，请核对平台记录`} /> :
          <Button disabled={!q.data?.running || selected.directory_status !== "online"}
            onClick={() => Modal.confirm({
              title: `用原节点 ${selected.code} 重试一次？`,
              content: "上次申请结果未知。如果平台已签发账号，本次可能产生第二个账号。原设备只重试一次，成功后验证登录。",
              okText: "重试一次", cancelText: "取消",
              onOk: async () => {
                try {
                  const result = await command("identity.yuanhang.recover", {code: selected.code, profile_id: selected.profile_id});
                  message.success(result.message);
                } catch (error) {
                  message.error(String(error));
                } finally {
                  setNode(undefined);
                  q.refresh();
                }
              },
            })}>用原节点重试一次</Button>
        )}
        {selected?.registration === "unknown" && <p>
          上次申请时间：{time(selected.recovery_at || selected.creation?.requested_at)}。
          {selected.last_run?.operation === "application" ? selected.last_run.message : "原申请的具体失败原因未保留。"}
        </p>}
        <Details value={selected ?? node} />
      </Drawer>
    </>
  );
}
