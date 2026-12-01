from pydantic import BaseModel, ConfigDict, Field


class Intake(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class EndpointInput(Intake):
    '接收端由负责人核对接收地址与来源名称后，执行核验接收端。'
    field_1: str = Field(
        alias='接收地址',
        min_length=1,
    )
    field_2: str = Field(
        alias='来源名称',
        min_length=1,
    )
    field_3: str = Field(
        alias='协议版本',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class RouteInput(Intake):
    '转送规则由负责人核对消息类别与目的端点后，执行发布规则。'
    field_1: str = Field(
        alias='消息类别',
        min_length=1,
    )
    field_2: str = Field(
        alias='目的端点',
        min_length=1,
    )
    field_3: str = Field(
        alias='匹配顺序',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class PayloadInput(Intake):
    '报文样式由负责人核对报文类型与内容版本后，执行发布样式。'
    field_1: str = Field(
        alias='报文类型',
        min_length=1,
    )
    field_2: str = Field(
        alias='内容版本',
        min_length=1,
    )
    field_3: str = Field(
        alias='字节限制',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class ProducerInput(Intake):
    '发送方由负责人核对发送端编号与来源域后，执行确认接入。'
    field_1: str = Field(
        alias='发送端编号',
        min_length=1,
    )
    field_2: str = Field(
        alias='来源域',
        min_length=1,
    )
    field_3: str = Field(
        alias='接入时间',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class ConsumerInput(Intake):
    '消费者由负责人核对消费组与执行节点后，执行确认消费组。'
    field_1: str = Field(
        alias='消费组',
        min_length=1,
    )
    field_2: str = Field(
        alias='执行节点',
        min_length=1,
    )
    field_3: str = Field(
        alias='在线时限',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class PartitionInput(Intake):
    '分组路由由负责人核对队列编号与分组字段后，执行启用分组。'
    field_1: str = Field(
        alias='队列编号',
        min_length=1,
    )
    field_2: str = Field(
        alias='分组字段',
        min_length=1,
    )
    field_3: str = Field(
        alias='消费组别',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class ClaimInput(Intake):
    '租约记录由负责人核对执行节点与领取时刻后，执行确认租约。'
    field_1: str = Field(
        alias='执行节点',
        min_length=1,
    )
    field_2: str = Field(
        alias='领取时刻',
        min_length=1,
    )
    field_3: str = Field(
        alias='到期时刻',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class ReceiptInput(Intake):
    '完成回执由负责人核对投递编号与回执内容后，执行签收回执。'
    field_1: str = Field(
        alias='投递编号',
        min_length=1,
    )
    field_2: str = Field(
        alias='回执内容',
        min_length=1,
    )
    field_3: str = Field(
        alias='确认时刻',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class RetryInput(Intake):
    '重投计划由负责人核对原始编号与计划时刻后，执行确认重投。'
    field_1: str = Field(
        alias='原始编号',
        min_length=1,
    )
    field_2: str = Field(
        alias='计划时刻',
        min_length=1,
    )
    field_3: str = Field(
        alias='尝试上限',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class QuarantineInput(Intake):
    '隔离记录由负责人核对拒绝原因与报文编号后，执行转入隔离。'
    field_1: str = Field(
        alias='拒绝原因',
        min_length=1,
    )
    field_2: str = Field(
        alias='报文编号',
        min_length=1,
    )
    field_3: str = Field(
        alias='处置时限',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class ReplayInput(Intake):
    '重放申请由负责人核对起始序号与截止序号后，执行核准重放。'
    field_1: str = Field(
        alias='起始序号',
        min_length=1,
    )
    field_2: str = Field(
        alias='截止序号',
        min_length=1,
    )
    field_3: str = Field(
        alias='重放原因',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )
    field_8: str | None = Field(
        alias='节点名称',
        default=None,
    )


class CursorInput(Intake):
    '消费进度由负责人核对最后序号与节点名称后，执行登记进度。'
    field_1: str = Field(
        alias='最后序号',
        min_length=1,
    )
    field_2: str = Field(
        alias='节点名称',
        min_length=1,
    )
    field_3: str = Field(
        alias='确认时刻',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class WindowInput(Intake):
    '调度时段由负责人核对窗口起点与窗口终点后，执行确认时段。'
    field_1: str = Field(
        alias='窗口起点',
        min_length=1,
    )
    field_2: str = Field(
        alias='窗口终点',
        min_length=1,
    )
    field_3: str = Field(
        alias='消费额度',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class BatchInput(Intake):
    '投递批次由负责人核对批次编号与来源端点后，执行确认批次。'
    field_1: str = Field(
        alias='批次编号',
        min_length=1,
    )
    field_2: str = Field(
        alias='来源端点',
        min_length=1,
    )
    field_3: str = Field(
        alias='目标队列',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class RetentionInput(Intake):
    '留存规则由负责人核对保留日期与清理范围后，执行发布规则。'
    field_1: str = Field(
        alias='保留日期',
        min_length=1,
    )
    field_2: str = Field(
        alias='清理范围',
        min_length=1,
    )
    field_3: str = Field(
        alias='归档位置',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class AuditInput(Intake):
    '回执核对由负责人核对请求编号与处理结论后，执行提交核对。'
    field_1: str = Field(
        alias='请求编号',
        min_length=1,
    )
    field_2: str = Field(
        alias='处理结论',
        min_length=1,
    )
    field_3: str = Field(
        alias='核对人员',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class NoticeInput(Intake):
    '投递提醒由负责人核对异常类别与接收岗位后，执行确认提醒。'
    field_1: str = Field(
        alias='异常类别',
        min_length=1,
    )
    field_2: str = Field(
        alias='接收岗位',
        min_length=1,
    )
    field_3: str = Field(
        alias='提醒时限',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


class HandoverInput(Intake):
    '节点交接由负责人核对交出节点与接手节点后，执行完成交接。'
    field_1: str = Field(
        alias='交出节点',
        min_length=1,
    )
    field_2: str = Field(
        alias='接手节点',
        min_length=1,
    )
    field_3: str = Field(
        alias='生效时刻',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_5: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_6: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_7: str | None = Field(
        alias='附注',
        default=None,
    )


PAYLOADS = {
    'endpoint': EndpointInput,
    'route': RouteInput,
    'payload': PayloadInput,
    'producer': ProducerInput,
    'consumer': ConsumerInput,
    'partition': PartitionInput,
    'claim': ClaimInput,
    'receipt': ReceiptInput,
    'retry': RetryInput,
    'quarantine': QuarantineInput,
    'replay': ReplayInput,
    'cursor': CursorInput,
    'window': WindowInput,
    'batch': BatchInput,
    'retention': RetentionInput,
    'audit': AuditInput,
    'notice': NoticeInput,
    'handover': HandoverInput,
}
