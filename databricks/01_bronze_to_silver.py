# Databricks job: Event Hubs -> Bronze -> Silver (Delta Lake on ADLS Gen2).
#
# STATUS: design code for the Azure deployment. It is syntactically valid
# Python (py_compile checked locally) but has NOT been executed on Azure in
# Phase 2 -- no Azure resources exist yet, so Azure throughput/freshness/cost
# are unmeasured. The local equivalent that IS measured is
# src/shelfsignal/pipeline.py (see docs/azure-architecture.md mapping table).
#
# Mapping to local runner:
#   Event Hubs (Kafka endpoint)  <-> bronze ingest_day partitions replayed
#   Structured Streaming trigger <-> micro-batch replay in ingest order
#   dropDuplicatesWithinWatermark<-> bounded dedupe window by event_id
#   withWatermark(7 days)        <-> watermark + allowed-lateness policy
#   contract UDF + quarantine    <-> fast_validate + quarantine output
#   Delta MERGE into Silver      <-> idempotent apply (replay-safe)
from pyspark.sql import SparkSession
from pyspark.sql import functions as F
from pyspark.sql.types import (IntegerType, LongType, StringType, StructField,
                               StructType)
from delta.tables import DeltaTable

EVENT_HUBS_NAMESPACE = "shelfsignal-eh"          # placeholder, Phase 5 Bicep
EVENT_HUB_NAME = "retail-events"
ADLS_ROOT = "abfss://lake@shelfsignal.dfs.core.windows.net"
BRONZE_PATH = f"{ADLS_ROOT}/bronze/retail_events"
SILVER_PATH = f"{ADLS_ROOT}/silver/retail_events"
QUARANTINE_PATH = f"{ADLS_ROOT}/quarantine/retail_events"
CHECKPOINT_PATH = f"{ADLS_ROOT}/checkpoints/bronze_to_silver"

EVENT_SCHEMA = StructType([
    StructField("event_id", StringType()),
    StructField("event_type", StringType()),
    StructField("event_time_epoch", LongType()),
    StructField("ingest_time_epoch", LongType()),
    StructField("store_id", IntegerType()),
    StructField("sku_id", IntegerType()),
    StructField("region", StringType()),
    StructField("source_system", StringType()),
    StructField("quantity", IntegerType()),
    StructField("reported_stock", IntegerType()),
    StructField("unit_price_cents", IntegerType()),
    StructField("supplier_id", IntegerType()),
    StructField("expected_time_epoch", LongType()),
])


def contract_violations():
    """Mirror of shelfsignal.contracts rules as a reason-code column."""
    return (
        F.when(~F.col("event_type").isin(
            "sale", "inventory", "delivery", "return", "price_promo"),
            "unknown_event_type")
        .when(F.col("event_id").isNull() | F.col("store_id").isNull()
              | F.col("sku_id").isNull(), "missing_field")
        .when(F.col("store_id") < 1, "below_minimum:store_id")
        .when(F.col("event_type").isin("sale", "delivery", "return")
              & (F.col("quantity").isNull() | (F.col("quantity") < 1)),
              "below_minimum:quantity")
        .when((F.col("event_type") == "inventory")
              & (F.col("reported_stock").isNull() | (F.col("reported_stock") < 0)),
              "below_minimum:reported_stock")
        .when(F.col("ingest_time_epoch") < F.col("event_time_epoch"), "time_order")
    )


def merge_into_silver(batch_df, batch_id):
    """Idempotent Delta MERGE keyed by event_id: replay never double-counts."""
    spark = batch_df.sparkSession
    if DeltaTable.isDeltaTable(spark, SILVER_PATH):
        (DeltaTable.forPath(spark, SILVER_PATH).alias("silver")
         .merge(batch_df.alias("updates"), "silver.event_id = updates.event_id")
         .whenNotMatchedInsertAll()
         .execute())
    else:
        (batch_df.write.format("delta").mode("overwrite")
         .partitionBy("event_type").save(SILVER_PATH))


def main():
    spark = SparkSession.builder.appName("shelfsignal-bronze-to-silver").getOrCreate()

    # Event Hubs via its Kafka endpoint; partition key = store_id upstream.
    raw = (spark.readStream.format("kafka")
           .option("kafka.bootstrap.servers",
                   f"{EVENT_HUBS_NAMESPACE}.servicebus.windows.net:9093")
           .option("subscribe", EVENT_HUB_NAME)
           .option("startingOffsets", "latest")
           .load())

    bronze = (raw.select(F.from_json(F.col("value").cast("string"),
                                     EVENT_SCHEMA).alias("e"))
              .select("e.*")
              .withColumn("event_time", F.to_timestamp(F.col("event_time_epoch")))
              .withColumn("ingest_lag_seconds",
                          F.col("ingest_time_epoch") - F.col("event_time_epoch"))
              .withColumn("is_late_arrival", F.col("ingest_lag_seconds") > 1800)
              .withColumn("_quarantine_reason", contract_violations()))

    valid = (bronze.filter(F.col("_quarantine_reason").isNull())
             .drop("_quarantine_reason")
             .withWatermark("event_time", "7 days")
             .dropDuplicatesWithinWatermark(["event_id"]))

    quarantine = bronze.filter(F.col("_quarantine_reason").isNotNull())

    silver_query = (valid.writeStream
                    .foreachBatch(merge_into_silver)
                    .option("checkpointLocation", f"{CHECKPOINT_PATH}/silver")
                    .trigger(processingTime="5 minutes")
                    .start())
    quarantine_query = (quarantine.writeStream.format("delta")
                        .outputMode("append")
                        .option("checkpointLocation", f"{CHECKPOINT_PATH}/quarantine")
                        .trigger(processingTime="5 minutes")
                        .start(QUARANTINE_PATH))
    spark.streams.awaitAnyTermination()
    silver_query.awaitTermination()
    quarantine_query.awaitTermination()


if __name__ == "__main__":
    main()
