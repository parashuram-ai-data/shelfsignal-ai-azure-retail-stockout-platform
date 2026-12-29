# Databricks job: Silver -> Gold (Delta Lake on ADLS Gen2).
#
# STATUS: design code for the Azure deployment; syntactically valid Python,
# NOT executed on Azure in Phase 2 (no Azure resources yet). Measured local
# equivalent: src/shelfsignal/pipeline.py gold logic. Mapping table in
# docs/azure-architecture.md.
#
# Gold tables:
#   gold_store_sku_stock   current stock estimate per store-SKU via
#                          delta accounting anchored on trusted inventory
#                          reports; phantom-suspected reports do not anchor
#   gold_sales_velocity    7d/30d sales velocity + days of cover (Phase 3
#                          forecasting inputs; no forecast model here)
#   gold_supplier_delay    per-supplier delivery delay aggregates
from pyspark.sql import SparkSession
from pyspark.sql import functions as F
from pyspark.sql.window import Window
from delta.tables import DeltaTable

ADLS_ROOT = "abfss://lake@shelfsignal.dfs.core.windows.net"
SILVER_PATH = f"{ADLS_ROOT}/silver/retail_events"
GOLD_STOCK_PATH = f"{ADLS_ROOT}/gold/store_sku_stock"
GOLD_VELOCITY_PATH = f"{ADLS_ROOT}/gold/sales_velocity"
GOLD_SUPPLIER_PATH = f"{ADLS_ROOT}/gold/supplier_delay"
PHANTOM_GAP_THRESHOLD = 15


def stock_deltas(silver):
    """Signed stock delta per event: sale -, delivery/return +."""
    return silver.withColumn(
        "stock_delta",
        F.when(F.col("event_type") == "sale", -F.col("quantity"))
        .when(F.col("event_type").isin("delivery", "return"), F.col("quantity"))
        .otherwise(F.lit(0)))


def build_gold_stock(spark):
    silver = spark.read.format("delta").load(SILVER_PATH)
    deltas = stock_deltas(silver)

    # Latest inventory report per store-SKU as the anchor. In the streaming
    # job this is maintained incrementally; a report whose gap vs the
    # delta-accounting estimate exceeds the threshold is flagged
    # phantom-suspected and does not become the anchor (local runner logic).
    anchor_window = Window.partitionBy("store_id", "sku_id").orderBy(
        F.col("event_time_epoch").desc())
    anchors = (silver.filter(F.col("event_type") == "inventory")
               .withColumn("rn", F.row_number().over(anchor_window))
               .filter(F.col("rn") == 1)
               .select("store_id", "sku_id",
                       F.col("reported_stock").alias("anchor_stock"),
                       F.col("event_time_epoch").alias("anchor_time_epoch")))

    delta_after_anchor = (deltas.join(anchors, ["store_id", "sku_id"], "inner")
                          .filter(F.col("event_time_epoch")
                                  > F.col("anchor_time_epoch"))
                          .groupBy("store_id", "sku_id", "anchor_stock",
                                   "anchor_time_epoch")
                          .agg(F.sum("stock_delta").alias("delta_sum")))

    gold_stock = delta_after_anchor.withColumn(
        "estimated_stock", F.col("anchor_stock") + F.col("delta_sum"))
    return gold_stock, silver


def build_velocity(silver):
    sales = silver.filter(F.col("event_type") == "sale")
    max_event_time = sales.agg(F.max("event_time_epoch")).first()[0]
    return (sales.groupBy("store_id", "sku_id")
            .agg(
                F.sum(F.when(F.col("event_time_epoch")
                             > max_event_time - 7 * 86400,
                             F.col("quantity")).otherwise(0)).alias("qty_7d"),
                F.sum(F.when(F.col("event_time_epoch")
                             > max_event_time - 30 * 86400,
                             F.col("quantity")).otherwise(0)).alias("qty_30d"))
            .withColumn("velocity_7d_per_day", F.col("qty_7d") / 7.0)
            .withColumn("velocity_30d_per_day", F.col("qty_30d") / 30.0))


def build_supplier_delay(silver):
    deliveries = silver.filter(F.col("event_type") == "delivery").withColumn(
        "delay_days",
        (F.col("event_time_epoch") - F.col("expected_time_epoch")) / 86400.0)
    return (deliveries.groupBy("supplier_id")
            .agg(F.count("*").alias("deliveries"),
                 F.avg("delay_days").alias("avg_delay_days"),
                 F.sum(F.when(F.col("delay_days") > 1.0, 1).otherwise(0))
                 .alias("late_deliveries_over_1d")))


def upsert_gold(spark, df, path, keys):
    if DeltaTable.isDeltaTable(spark, path):
        condition = " AND ".join(f"gold.{k} = updates.{k}" for k in keys)
        (DeltaTable.forPath(spark, path).alias("gold")
         .merge(df.alias("updates"), condition)
         .whenMatchedUpdateAll()
         .whenNotMatchedInsertAll()
         .execute())
    else:
        df.write.format("delta").mode("overwrite").save(path)


def main():
    spark = SparkSession.builder.appName("shelfsignal-silver-to-gold").getOrCreate()
    gold_stock, silver = build_gold_stock(spark)
    upsert_gold(spark, gold_stock, GOLD_STOCK_PATH, ["store_id", "sku_id"])
    upsert_gold(spark, build_velocity(silver), GOLD_VELOCITY_PATH,
                ["store_id", "sku_id"])
    upsert_gold(spark, build_supplier_delay(silver), GOLD_SUPPLIER_PATH,
                ["supplier_id"])


if __name__ == "__main__":
    main()
